"""L4 事实层：投影（projection）注册表、唯一写出口与重建。

事实层回答两个问题：
  1. **谁是权威源（SSOT）** —— hub.db 的 `plans` 表；外部文件只是它的派生视图。
  2. **投影丢了 / 漂移了能不能重建** —— 必须能，否则它不是投影，是第二个权威源。

改造前（2026-12-14 审计）：
  · `claw:/root/today-plan.txt` 的写入在 `plans.approve_and_push` 与
    `mcp_face.plan_approve` 各写一遍（ssh + printf），格式与转义各一套；
  · 内容只在「批准那一刻」生成并推送 —— 文件被删、写失败、被覆盖之后
    没有任何命令能从权威源重建（只能再「批准」一次，语义上像在改决定）；
  · 没有任何东西比对「投影现在是什么」与「权威源应产出什么」，
    漂移只能等用户早上自己发现计划不对。所谓「周体检」并不存在。

现在：
  · `PROJECTIONS` 注册表声明 id / source / target / render（render 只读，不写库）；
  · `push()` 是唯一写出口（base64 传输，逐字节可校验），每次结果落 `projection_state`；
  · 目标主机必须由 opts 显式给出（fail-closed，不猜主机——12-14 测试污染生产的教训）；
  · `verify()` 读回远端逐字节比对，漂移可被发现；
  · `rebuild()` 从权威源重渲染覆盖 —— 删掉投影也能恢复；
  · `jobs.projection_guard` 每日 06:30 校验，漂移自动重建并经 L5 告警。

架构断言（tests/test_arch.py）：
  A8  每张表的写语句只允许出现在声明它的属主模块（shared 表须显式登记）
  A9  `today-plan.txt` 的写入代码只允许出现在本模块（投影唯一写出口）
  A10 投影 render 函数体内不得出现写 SQL（投影不得反向成为权威源）
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import pathlib
import shlex
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

log = logging.getLogger("hub.projections")

CST = timezone(timedelta(hours=8))
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]


@dataclass(frozen=True)
class Projection:
    """一条投影的声明：从哪个权威源渲染、写到哪、怎么渲染。"""
    id: str
    source: str                       # 权威源声明（人类可读，供审计）
    target: str                       # 逻辑目标 "claw:/root/today-plan.txt"
    render: Callable[..., str | None]  # (conn, **params) -> 文本；None=无可用权威源
    host_opt: str = "claw_ssh"
    # 不设默认生产主机：目标主机必须由 opts 显式给出（生产由 main.py 从 CLAW_SSH 注入）。
    # 2026-12-14 事故：dev 上跑 pytest 时 plan_approve 用默认主机 ssh 到真实 claw，
    # 把 /root/today-plan.txt 覆盖成了「明日计划（2099-01-01）」——测试污染生产投影。
    # 与 L1 同一条原则：配置缺失 fail-closed，绝不猜目标。
    host_default: str | None = None


def _today_tomorrow() -> tuple[str, str]:
    now = datetime.now(CST)
    return now.strftime("%Y-%m-%d"), (now + timedelta(days=1)).strftime("%Y-%m-%d")


def render_today_plan(conn, plan_date: str | None = None) -> str | None:
    """权威源 = plans 表（status='approved'）；产出 claw 晨间简报读的纯文本摘要。

    plan_date 显式给出时（批准即写）只认那一行；为空时（巡检 / rebuild）
    取今天与明天中**较晚**的那条已批准计划：22:15 定稿的是「明天」，
    次日零点后它就是「今天」——两种时刻命中同一行，跨零点不会错位。
    严格批准制下 draft 不产出投影：返回 None 表示「无可用权威源」（不是故障）。
    """
    from hub import plans

    if plan_date:
        row = conn.execute(
            "SELECT plan_date, COALESCE(approved_json, draft_json) AS doc FROM plans "
            "WHERE plan_date=? AND status='approved'", (plan_date,)).fetchone()
    else:
        today, tomorrow = _today_tomorrow()
        row = conn.execute(
            "SELECT plan_date, COALESCE(approved_json, draft_json) AS doc FROM plans "
            "WHERE plan_date IN (?,?) AND status='approved' "
            "ORDER BY plan_date DESC LIMIT 1", (today, tomorrow)).fetchone()
    if row is None:
        return None
    return plans._summary(json.loads(row["doc"]), row["plan_date"])


PROJECTIONS: tuple[Projection, ...] = (
    Projection(
        id="claw_today_plan",
        source="plans.approved_json (status='approved', plan_date in {today,tomorrow})",
        target="claw:/root/today-plan.txt",
        render=render_today_plan,
    ),
)

_BY_ID = {p.id: p for p in PROJECTIONS}


# ---------------------------------------------------------------- 内部工具

def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _split_target(target: str) -> tuple[str, str]:
    """'claw:/root/x.txt' -> ('claw', '/root/x.txt')"""
    host, _, path = target.partition(":")
    return host, path


def _resolve(p: Projection, opts: dict | None) -> tuple[str | None, str]:
    """逻辑目标 -> 实际 ssh host + 远端路径。host 必须由 opts 显式给出（fail-closed）。"""
    _, path = _split_target(p.target)
    host = (opts or {}).get(p.host_opt) or p.host_default
    return host, path


def _no_host_error(p: Projection) -> str:
    return "未配置 %s：投影目标主机 fail-closed，不猜主机（生产由 main.py 注入）" % p.host_opt


class _Proc:
    """默认执行器的返回形状（与测试里的 fake proc 对齐：returncode + stdout）。"""
    __slots__ = ("returncode", "stdout")

    def __init__(self, returncode: int, stdout: str = ""):
        self.returncode = returncode
        self.stdout = stdout


async def _default_exec(cmd):
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, _err = await proc.communicate()
    return _Proc(proc.returncode, out.decode("utf-8", "replace"))


async def _exec(executor, cmd):
    """统一执行器约定：await executor(cmd) -> 带 returncode / stdout 的对象。"""
    proc = await asyncio.wait_for((executor or _default_exec)(cmd), 30)
    rc = getattr(proc, "returncode", 1)
    out = getattr(proc, "stdout", "") or ""
    if isinstance(out, bytes):
        out = out.decode("utf-8", "replace")
    return rc, out


def _write_cmd(path: str, content: str) -> str:
    """远端命令：base64 传输后解码重定向。

    不用 shlex.quote 直接拼文本：摘要含中文、换行、竖线、括号，shell 转义一旦
    有一处置漏就会写出半个文件且 exit=0（「成功」的损坏比失败更糟）。
    base64 字母表无 shell 元字符，且能保证逐字节一致——verify 才有意义。
    """
    payload = base64.b64encode(content.encode("utf-8")).decode("ascii")
    return "printf %s " + shlex.quote(payload) + " | base64 -d > " + shlex.quote(path)


# ---------------------------------------------------------------- 台账

def _state(conn, pid: str):
    return conn.execute("SELECT * FROM projection_state WHERE id=?", (pid,)).fetchone()


def _mark_written(conn, pid: str, p: Projection, *, content_hash: str, nbytes: int,
                  ok: bool, error: str | None = None) -> None:
    conn.execute(
        "INSERT INTO projection_state(id,target,source,content_hash,content_bytes,"
        "last_written_at,last_ok,last_error) "
        "VALUES(?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'),?,?) "
        "ON CONFLICT(id) DO UPDATE SET target=excluded.target, source=excluded.source, "
        "content_hash=excluded.content_hash, content_bytes=excluded.content_bytes, "
        "last_written_at=excluded.last_written_at, last_ok=excluded.last_ok, "
        "last_error=excluded.last_error",
        (pid, p.target, p.source, content_hash, nbytes, 1 if ok else 0, error))
    if ok:
        conn.execute("UPDATE projection_state SET drift=0 WHERE id=?", (pid,))
    conn.commit()


def _mark_verified(conn, pid: str, p: Projection, *, drift: bool) -> None:
    """校验结果落台账；从未写过的投影也要有行（首次校验即首次留证）。"""
    conn.execute(
        "INSERT INTO projection_state(id,target,source,verified_at,drift) "
        "VALUES(?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'),?) "
        "ON CONFLICT(id) DO UPDATE SET "
        "verified_at=excluded.verified_at, drift=excluded.drift",
        (pid, p.target, p.source, 1 if drift else 0))
    conn.commit()


def state(conn) -> list[dict]:
    """投影台账快照（healthz / CLI 用）。"""
    rows = conn.execute("SELECT * FROM projection_state ORDER BY id").fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- 写 / 验 / 重建

async def push(conn, pid: str, *, opts: dict | None = None, executor=None,
               force: bool = False, **params) -> dict:
    """把投影从权威源重新渲染并写出去 —— **唯一写出口**。

    幂等：内容 hash 与上次成功写入一致且未 force → 不触碰远端（省一次 SSH）。
    返回 {"id","ok","written","unchanged","skipped","hash","error"}；
    ssh 失败不抛异常，落台账 last_ok=0 + last_error 并返回 ok=False（L5 不许伪造成功）。
    """
    p = _BY_ID.get(pid)
    if p is None:
        return {"id": pid, "ok": False, "written": False, "unchanged": False,
                "skipped": None, "hash": None, "error": "unknown projection: %s" % pid}
    content = p.render(conn, **params)
    if content is None:
        return {"id": pid, "ok": True, "written": False, "unchanged": False,
                "skipped": "no_source", "hash": None, "error": None}
    h = _sha(content)
    if not force:
        st = _state(conn, pid)
        if st is not None and int(st["last_ok"] or 0) and st["content_hash"] == h:
            return {"id": pid, "ok": True, "written": False, "unchanged": True,
                    "skipped": None, "hash": h, "error": None}
    host, path = _resolve(p, opts)
    err = None
    if not host:
        err = _no_host_error(p)
    else:
        try:
            rc, _out = await _exec(executor, ["ssh", *SSH_OPTS, host, _write_cmd(path, content)])
            if rc != 0:
                err = "ssh write exit %s" % rc
        except Exception as e:
            err = "%s: %s" % (type(e).__name__, e)
    ok = err is None
    nbytes = len(content.encode("utf-8"))
    _mark_written(conn, pid, p, content_hash=h, nbytes=nbytes, ok=ok, error=err)
    if ok:
        log.info("projection %s written target=%s bytes=%d hash=%s", pid, p.target, nbytes, h)
    else:
        log.error("projection %s write failed target=%s err=%s", pid, p.target, err)
    return {"id": pid, "ok": ok, "written": ok, "unchanged": False, "skipped": None,
            "hash": h, "error": err}


async def verify(conn, pid: str, *, opts: dict | None = None, executor=None,
                 plan_date: str | None = None) -> dict:
    """读回远端逐字节比对权威源渲染结果。漂移只报告不修复（修复是 guard/rebuild 的事）。"""
    p = _BY_ID.get(pid)
    if p is None:
        return {"id": pid, "ok": False, "drift": None, "error": "unknown projection: %s" % pid}
    content = p.render(conn, plan_date=plan_date) if plan_date else p.render(conn)
    if content is None:
        return {"id": pid, "ok": True, "skipped": "no_source", "drift": False, "error": None}
    want = _sha(content)
    host, path = _resolve(p, opts)
    if not host:
        return {"id": pid, "ok": False, "drift": None, "expected": want, "actual": None,
                "error": _no_host_error(p)}
    err = None
    out = ""
    try:
        rc, out = await _exec(executor, ["ssh", *SSH_OPTS, host, "cat " + shlex.quote(path)])
        if rc != 0:
            err = "ssh read exit %s" % rc
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
    if err is not None:
        return {"id": pid, "ok": False, "drift": None, "expected": want, "actual": None,
                "error": err}
    got = _sha(out)
    drift = got != want
    _mark_verified(conn, pid, p, drift=drift)
    if drift:
        log.warning("projection %s drift target=%s expected=%s actual=%s bytes=%d",
                    pid, p.target, want, got, len(out.encode("utf-8")))
    return {"id": pid, "ok": not drift, "drift": drift, "expected": want, "actual": got,
            "remote_bytes": len(out.encode("utf-8")), "error": None}


async def verify_all(conn, *, opts: dict | None = None, executor=None) -> list[dict]:
    return [await verify(conn, p.id, opts=opts, executor=executor) for p in PROJECTIONS]


async def rebuild(conn, pid: str | None = None, *, opts: dict | None = None,
                  executor=None, plan_date: str | None = None) -> list[dict]:
    """从权威源重建投影。force=True：不看缓存 hash，无条件覆盖远端（重建的语义）。

    plan_date 给定时只重建那一日计划的投影（运维：修复某天被写坏的投影）。
    """
    ids = [p.id for p in PROJECTIONS] if pid is None else [pid]
    params = {"plan_date": plan_date} if plan_date else {}
    return [await push(conn, i, opts=opts, executor=executor, force=True, **params)
            for i in ids]


# ---------------------------------------------------------------- CLI

def _cli(argv=None) -> int:
    """运维入口：--list / --verify / --rebuild [ID|all]"""
    import argparse

    from hub import db as hubdb

    ap = argparse.ArgumentParser(prog="hub.projections", description="L4 投影运维")
    ap.add_argument("--db", default="/opt/hub/hub.db")
    ap.add_argument("--ssh", default=None, help="覆盖 claw ssh host（默认 root@claw.sunrong.site）")
    ap.add_argument("--list", action="store_true", help="列出投影与台账状态")
    ap.add_argument("--verify", action="store_true", help="逐字节校验权威源与投影")
    ap.add_argument("--rebuild", nargs="?", const="all", default=None, metavar="ID")
    ap.add_argument("--date", default=None, help="只处理指定 plan_date 的计划投影（运维修复用）")
    args = ap.parse_args(argv)

    conn = hubdb.connect(args.db)
    hubdb.migrate(conn, str(pathlib.Path(__file__).resolve().parents[2] / "migrations"))
    opts = {"claw_ssh": args.ssh} if args.ssh else {}

    out: dict = {}
    if args.list or not (args.verify or args.rebuild):
        items = []
        for p in PROJECTIONS:
            st = _state(conn, p.id)
            items.append({"id": p.id, "source": p.source, "target": p.target,
                          "state": dict(st) if st is not None else None})
        out["projections"] = items
    if args.verify:
        if args.date:
            out["verify"] = [asyncio.run(verify(conn, p.id, opts=opts, plan_date=args.date))
                             for p in PROJECTIONS]
        else:
            out["verify"] = asyncio.run(verify_all(conn, opts=opts))
    if args.rebuild:
        pid = None if args.rebuild == "all" else args.rebuild
        out["rebuild"] = asyncio.run(rebuild(conn, pid, opts=opts, plan_date=args.date))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    bad = [r for key in ("verify", "rebuild") for r in out.get(key, [])
           if not r.get("ok") and not r.get("skipped")]
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(_cli())
