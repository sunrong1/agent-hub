"""12-09 回归：计划落库时序 + 进程组清理 + 定稿发布串在作业内。

时序坑（12-09 实测）：CLI 是 wrapper，真正干活的 python3 是子进程。
    超时只 kill wrapper → 子进程变孤儿继续跑：作业 07:52:52 报 timeout，
    孤儿 07:55:06 才落库（晚 2 分 14 秒）。
    → 「计划晚于作业结束」→ 21:40 的定稿发布早于落库 → 发布上一版，
       再被随后的 upsert 打回 status='draft'。
"""
import asyncio
import inspect
import json
import os
import signal
import time
from datetime import datetime, timedelta, timezone

import pytest

from hub import nightly, plans
from hub.adapters import _exec, _kill_marker, _kill_tree
from hub.service import NIGHTLY_TIMEOUT, build_scheduler


FIXED = [{"name": "锻炼", "start": "07:00", "end": "07:40"},
         {"name": "亲子实验", "start": "19:30", "end": "20:30"}]


def _tomorrow():
    """2026-12-10 修复：generate_plan 内部动态算明天，测试写死日期 → 日期炸弹
    （12-09 写死 12-10 当天能过，12-10 起全量挂起）。必须与被测代码同源。"""
    return (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=1)).strftime("%Y-%m-%d")


def _seed_kv(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks',?)",
                 (json.dumps(FIXED, ensure_ascii=False),))
    conn.commit()


# ---------- 进程组清理 ----------

def test_exec_uses_new_session():
    """子进程必须独立成组，否则 kill 不到真正干活的 python3。"""
    src = inspect.getsource(_exec)
    assert "start_new_session=True" in src


def test_exec_kills_process_group_on_timeout():
    src = inspect.getsource(_exec)
    assert "await _kill_tree(proc, marker)" in src
    assert "proc.kill()" not in src.replace("            proc.kill()", "")


def test_exec_kills_tree_on_cancel():
    """上层取消（计划一落地就取消 CLI）也必须连锅端，否则留孤儿继续写库。"""
    src = inspect.getsource(_exec)
    assert "except asyncio.CancelledError:" in src
    assert "_kill_tree" in src.split("except asyncio.CancelledError:")[1][:200]


def test_kill_tree_uses_killpg():
    src = inspect.getsource(_kill_tree)
    assert "os.killpg" in src
    assert "signal.SIGKILL" in src


def test_kill_tree_actually_kills_children(tmp_path):
    """真跑一次：起一个会 sleep 的子进程，杀组后子进程必须消失。"""
    marker = tmp_path / "child_alive.txt"
    script = tmp_path / "s.sh"
    script.write_text(
        "#!/bin/sh\nsleep 30 &\nwait\n", encoding="utf-8")
    script.chmod(0o755)

    async def run():
        proc = await asyncio.create_subprocess_exec(
            "/bin/sh", str(script),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True)
        await asyncio.sleep(0.6)
        kids = _children_of(proc.pid)
        assert kids, "子进程没起来，测试前提不成立"
        await _kill_tree(proc)
        await asyncio.sleep(0.4)
        return kids

    def _children_of(pid):
        try:
            out = subprocess_run(["pgrep", "-P", str(pid)])
        except Exception:
            return []
        return [x for x in out.split() if x]

    kids = asyncio.run(run())
    time.sleep(0.5)
    for k in kids:
        assert not os.path.exists("/proc/%s" % k), "子进程 %s 仍存活 → 孤儿泄漏" % k


def subprocess_run(cmd):
    import subprocess
    return subprocess.run(cmd, capture_output=True, text=True).stdout


# ---------- 落库即取消 ----------

class _FakeAdapter:
    """模拟：CLI 持续跑，N 秒后才把计划写进库。"""

    def __init__(self, conn, plan_date, land_after_s=1.0):
        self.conn = conn
        self.plan_date = plan_date
        self.land_after_s = land_after_s
        self.cancelled = False
        self.ran_seconds = 0.0
        self.new_draft: dict | None = None

    async def run(self, task, *, model=None, timeout_s=180, session=None,
                  toolsets=None):
        import time as _t
        t0 = _t.monotonic()
        try:
            while True:
                await asyncio.sleep(0.05)
                self.ran_seconds = _t.monotonic() - t0
                if self.ran_seconds >= self.land_after_s:
                    draft = self.new_draft or {"fixed_blocks": FIXED, "tasks": [],
                                               "carry_over": []}
                    self.conn.execute(
                        "INSERT OR REPLACE INTO plans(plan_date,draft_json,"
                        "generated_by,agent_id,status) VALUES(?,?,?,?,?)",
                        (self.plan_date, json.dumps(draft, ensure_ascii=False),
                         "hermes", "dev", "draft"))
                    self.conn.commit()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


def test_generate_plan_returns_as_soon_as_plan_lands(conn):
    """计划一落地就返回，不等 CLI 自然结束。"""
    _seed_kv(conn)
    tomorrow = _tomorrow()
    conn.execute("DELETE FROM plans WHERE plan_date=?", (tomorrow,))
    conn.commit()
    ad = _FakeAdapter(conn, tomorrow, land_after_s=1.0)
    r = asyncio.run(nightly.generate_plan(conn, {}, adapter=ad))
    assert r["status"] == "ok_saved"
    assert ad.cancelled, "落库后必须取消 CLI，否则继续烧资源"
    assert ad.ran_seconds < 30, "取消得太晚：%s s" % ad.ran_seconds


def test_generate_plan_cancels_adapter_process_group(conn):
    _seed_kv(conn)
    tomorrow = _tomorrow()
    conn.execute("DELETE FROM plans WHERE plan_date=?", (tomorrow,))
    conn.commit()
    ad = _FakeAdapter(conn, tomorrow, land_after_s=0.8)
    asyncio.run(nightly.generate_plan(conn, {}, adapter=ad))
    assert ad.cancelled


def test_generate_plan_reports_timeout_when_never_lands(conn):
    _seed_kv(conn)
    tomorrow = _tomorrow()
    conn.execute("DELETE FROM plans WHERE plan_date=?", (tomorrow,))
    conn.commit()

    class _NeverLands(_FakeAdapter):
        async def run(self, task, *, model=None, timeout_s=180, session=None,
                      toolsets=None):
            await asyncio.sleep(timeout_s)

    r = asyncio.run(nightly.generate_plan(
        conn, {"nightly_timeout_s": 2}, adapter=_NeverLands(conn, tomorrow)))
    assert r["status"] == "timeout"


def test_generate_plan_rewrites_when_plan_already_exists(conn):
    """明日这一行已存在时，必须真的重生成，不能命中旧行就取消 CLI。

    12-09 实测的隐患：21:30 跑时明天的计划往往已由早上的补跑生成过。
    判落地只看「有没有这一行」→ 立刻命中旧行 → 取消 CLI → 新计划没生成，
    还把旧版发布出去。save_plan 的 UPSERT 保留原 created_at，只能比 draft_json。
    """
    _seed_kv(conn)
    tomorrow = _tomorrow()
    old = {"fixed_blocks": FIXED, "tasks": [{"id": "old", "title": "旧版"}],
           "carry_over": []}
    conn.execute("INSERT INTO plans(plan_date,draft_json,generated_by,agent_id,status) "
                 "VALUES(?,?,?,?,?)",
                 (tomorrow, json.dumps(old, ensure_ascii=False), "hermes", "dev", "draft"))
    conn.commit()

    ad = _FakeAdapter(conn, tomorrow, land_after_s=1.0)
    ad.new_draft = {"fixed_blocks": FIXED, "tasks": [{"id": "new", "title": "新版"}],
                    "carry_over": []}
    r = asyncio.run(nightly.generate_plan(conn, {}, adapter=ad))

    assert r["status"] == "ok_saved"
    row = conn.execute("SELECT draft_json FROM plans WHERE plan_date=?",
                       (tomorrow,)).fetchone()
    assert "新版" in row["draft_json"], "旧计划没被重生成 → 发布了陈旧版本"
    assert ad.cancelled, "落库后应立即取消 CLI"


# ---------- 定稿发布串在作业内 ----------

def test_plan_job_chains_push_draft_for_approval(conn, monkeypatch):
    """严格批准制（2026-12-10）：生成后必须当场推草案待批准，不能只靠固定时刻的独立作业。
    （旧断言检查 approve_and_push 自动定稿，随严格批准制升级而作废）

    2026-12-14 L3 重构：原断言拆 service 源码找 push_draft_for_approval 字样，
    作业迁入 jobs.py 后必然失配。改为行为断言：mock 生成与推送，真跑一次作业，
    检查推送是否被调用 —— 这才是「串联」的证据，与代码长什么样无关。
    """
    calls = []

    async def fake_gen(c, o):
        return {"status": "ok_saved"}

    # 12-17：生产调用方显式传 executor（fail-closed 后不传 = 静默不投递）
    async def fake_push(c, date, ssh, executor=None):
        assert executor is not None, "生产调用方必须显式传 executor"
        calls.append(date)
        return {"ok": True, "pushed": True}

    monkeypatch.setattr(nightly, "generate_plan", fake_gen)
    monkeypatch.setattr(plans, "push_draft_for_approval", fake_push)

    s = build_scheduler(conn, "/nonexistent", {"nightly_catchup": False})
    asyncio.run(s.get_job("nightly_plan").func())
    assert calls, "nightly 作业内没有串草案推送 → 用户夜间对计划完全不可见"


def test_catchup_job_chains_push_draft_for_approval(conn, monkeypatch):
    """补跑作业同样串严格批准制的草案推送（2026-12-10 对齐）。

    2026-12-14：同 test_plan_job_chains_push_draft_for_approval，由源码断言改行为断言。
    补跑必须显式开 nightly_catchup=True，否则 handler 内部直接跳过。
    """
    calls = []

    async def fake_gen(c, o):
        return {"status": "ok_saved"}

    # 12-17：同上，补跑路径也必须显式传 executor
    async def fake_push(c, date, ssh, executor=None):
        assert executor is not None, "补跑调用方必须显式传 executor"
        calls.append(date)
        return {"ok": True}

    monkeypatch.setattr(nightly, "generate_plan", fake_gen)
    monkeypatch.setattr(plans, "push_draft_for_approval", fake_push)

    s = build_scheduler(conn, "/nonexistent", {"nightly_catchup": True})
    asyncio.run(s.get_job("nightly_plan_catchup").func())
    assert calls, "补跑作业没有串草案推送 → 重启后用户仍看不到当日计划"


def test_publish_job_still_exists_as_safety_net():
    s = build_scheduler(None, "/tmp/x", {"nightly_catchup": False})
    assert s.get_job("nightly_plan_publish") is not None


def test_kill_marker_reaches_setsid_descendants(tmp_path):
    """setsid 后代脱离进程组，killpg 打不到，必须靠 marker 补刀。

    12-09 实测：hermes 的 kernel runner 是 Ss（session leader），pgid/sid 都等于
    它自己，hub 的 killpg 只能杀到 CLI 主进程。marker 按 /proc/*/environ 精确匹配。
    """
    marker = "hubtest%d" % int(time.time())
    script = tmp_path / "setsid_child.sh"
    script.write_text("#!/bin/sh\nsetsid sleep 30 &\nwait\n", encoding="utf-8")
    script.chmod(0o755)

    env = dict(os.environ)
    env["HUB_CLI_MARKER"] = marker

    async def run():
        proc = await asyncio.create_subprocess_exec(
            "/bin/sh", str(script), start_new_session=True, env=env,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await asyncio.sleep(1.5)
        assert proc.returncode is None, "父进程提前退出"
        pgid = os.getpgid(proc.pid)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
        await asyncio.sleep(0.8)
        # 此刻 setsid 的 sleep 应该还活着（killpg 打不到），靠 marker 补刀
        n = _kill_marker(marker)
        await asyncio.sleep(0.5)
        return n

    killed = asyncio.run(run())
    assert killed >= 1, "marker 没匹配到任何进程"
    leftover = os.popen("ps -eo pid,cmd | grep '[s]leep 30' | wc -l").read().strip()
    assert leftover == "0", "setsid 后代仍残留: %s" % leftover


def test_kill_marker_ignores_unrelated_processes():
    """marker 必须精确匹配，不能按 cmdline 乱扫（会误杀 gateway 的 kernel runner）。"""
    assert _kill_marker("nonexistent-marker-xyz") == 0


def test_exec_injects_marker_env():
    """spawn 时必须注入 marker，否则补刀无从谈起。"""
    src = inspect.getsource(_exec)
    assert "HUB_CLI_MARKER" in src
    assert "env=env" in src
