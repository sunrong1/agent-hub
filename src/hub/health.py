"""跨机存活探测：hub 监控 claw（Reflection Agent 宿主）。

为什么需要：Reflection Agent 在 claw 上还承担多条执行型 cron + 个人微信投递，
claw 宕机 = 日常链路全断；而 hub 现有告警出口（周报/博客告警）本身走 claw，
claw 挂时告警发不出去。所以存活告警必须走**独立出口**：dev 本机 Hermes 的飞书 DM，
并且判退出码（规约 17：外部通知必须判返回码，失败必须可见）。

判定口径（V2，2026-12-08 修）：
  alive = ssh 可达 且 探测输出可解析 且 **至少有一个在跑的作业 next_run_at 仍在未来**
V1 写死 `REFLECT_SCRIPT = "fanshi_prefetch.py"`，一旦 claw 增删/改名反思作业，
探测就找不到 `reflect`，把「作业被删」误判成「调度器停摆」→ 连续误报（12-08 17:22
用户删掉 22:00 反思作业后，hub 连发 4 条存活告警，claw 实际健康）。
与模块注释一致：**有人主动增删作业不该被当成故障**；所以：
  - 找得到反思作业 → 它的 next_run_at 参与判定（且被暂停 ≠ 故障）
  - 找不到反思作业 → 只记 note=no_reflect_job，**不判死**
  - 真正的「调度器停摆」由「所有作业 next_run_at 都过期」来判定，不依赖任何单个作业

注意：本模块的 DB 写入必须在事件循环线程里做（sqlite3 连接有线程亲和性，
12-08 收割作业跨线程踩过），所以心跳作业是 async 但内部同步执行。
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess
from datetime import datetime, timezone

log = logging.getLogger("hub.health")

AGENT = "claw"
# hermes-dev 本机心跳：hermes gateway 的 cron ticker 每轮把 "<unix_ts> <pid>"
# 覆写进该文件（12-17 实测 ticker 约 30s 一轮）。dev 上没有 SSH 探针，这是
# 本机能拿到的最直接存活证据——不走 fake 绿灯，读真实心跳。
DEV_AGENT = "dev"
DEV_TICKER_PATH = "/root/.hermes/cron/ticker_heartbeat"
DEV_TICKER_STALE_SEC = 300  # 约 10 个 tick 周期；超过即视为调度器停摆
# 反思类作业的识别：脚本白名单 + 名称含「反思」。作业集会增删改名，不能只认一个脚本。
REFLECT_SCRIPTS = ("fanshi_prefetch.py", "meta_prefetch.py")
REFLECT_NAME_HINT = "反思"
# 2026-12-08 实测：dev 的 hermes send --list 会列出两个飞书 DM，但
# oc_f63152bb7c1b2babe5cfa11e115b52c9 已失效（飞书报 [230002] Bot/User can NOT be
# out of the chat，bot 已不在该会话），所以默认只投可用那一个；失效目标见 PRD §18。
DEFAULT_TARGETS = ("feishu:oc_7fad72dd32d133687e825f39d20ed882",)

# claw 侧 jobs.json 的真实字段（2026-12-08 实测）：next_run_at / state /
# last_status / last_run_at / failure_streak / paused_at / enabled
_PROBE_PY = (
    "import json;"
    "d=json.load(open('/root/.hermes/cron/jobs.json'));"
    "j=d['jobs'] if isinstance(d,dict) and 'jobs' in d else "
    "(list(d.values()) if isinstance(d,dict) else d);"
    "j=[x for x in j if isinstance(x,dict)];"
    "v=lambda x:{'name':x.get('name'),'script':x.get('script'),"
    "'next_run_at':x.get('next_run_at'),'state':x.get('state'),"
    "'last_status':x.get('last_status'),'last_run_at':x.get('last_run_at'),"
    "'failure_streak':x.get('failure_streak'),'paused_at':x.get('paused_at'),"
    "'enabled':x.get('enabled')};"
    "c=[x for x in j if x.get('script') in @R@ or @H@ in (x.get('name') or '')];"
    "print(json.dumps({'jobs':len(j),"
    "'enabled':sum(1 for x in j if x.get('enabled')),"
    "'reflects':[v(x) for x in c],'sched':[v(x) for x in j]},ensure_ascii=False))"
).replace("@R@", repr(REFLECT_SCRIPTS)).replace("@H@", repr(REFLECT_NAME_HINT))


def _clean_err(err) -> str:
    """hermes 的 stderr 前面全是 hermes-otel 插件日志，真正原因在最后一行。"""
    lines = [ln for ln in (err or "").splitlines()
             if ln.strip() and not ln.startswith("[hermes-otel]")]
    return (lines[-1] if lines else "")[:200]


def _run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                       errors="replace")
    return p.returncode, p.stdout, p.stderr


def _is_future(nxt, now):
    if not nxt:
        return False
    try:
        return datetime.fromisoformat(nxt) > now
    except Exception:
        return False


def probe_claw(opts, runner=None):
    """探测 claw，返回 (alive, detail)。runner 便于测试注入。"""
    runner = runner or _run
    host = opts.get("claw_ssh", "root@claw.sunrong.site")
    remote = "python3 -c " + shlex.quote(_PROBE_PY)
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, remote]
    try:
        rc, out, err = runner(cmd)
    except Exception as e:
        return False, {"reason": "probe_exception",
                       "error": "%s: %s" % (type(e).__name__, e)}
    if rc != 0:
        return False, {"reason": "ssh_failed", "rc": rc,
                       "stderr": (err or "")[:200]}
    try:
        data = json.loads((out or "").strip().splitlines()[-1])
    except Exception:
        return False, {"reason": "unparsable", "stdout": (out or "")[:200]}
    reflects = data.get("reflects") or []
    sched = data.get("sched") or []
    detail = {"jobs": data.get("jobs"), "enabled": data.get("enabled"),
              "reflects": reflects, "scheduled_future": []}
    if not reflects:
        # 作业被增删/改名 ≠ 故障（模块原注释的意图），只记一笔，不判死
        detail["note"] = "no_reflect_job"
    # 主动暂停不算故障：反思作业被暂停 → 视为存活
    if any(r.get("paused_at") or (r.get("state") not in (None, "scheduled"))
           for r in reflects):
        detail["note"] = "reflect_job_not_scheduled"
        return True, detail
    now = datetime.now(timezone.utc)
    future = []
    for s in sched:
        if s.get("paused_at"):
            continue
        if s.get("state") not in (None, "scheduled"):
            continue
        if _is_future(s.get("next_run_at"), now):
            future.append(s.get("name") or s.get("script"))
    detail["scheduled_future"] = future
    if not future:
        # 所有作业都没有未来的 next_run_at → 调度器真的停了
        detail["reason"] = "scheduler_stalled"
        return False, detail
    return True, detail


def check_claw(conn, opts, runner=None, now=None):
    """探测 + 落库 + 决定是否告警（连续 2 次失败才告警，恢复时发恢复通知）。"""
    alive, detail = probe_claw(opts, runner=runner)
    ts = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    prev = conn.execute(
        "SELECT alive, fail_streak FROM agent_health WHERE agent=? "
        "ORDER BY id DESC LIMIT 1", (AGENT,)).fetchone()
    streak = 0 if alive else (int(prev[1]) if prev else 0) + 1
    conn.execute(
        "INSERT INTO agent_health(agent,checked_at,alive,detail,fail_streak) "
        "VALUES(?,?,?,?,?)",
        (AGENT, ts, 1 if alive else 0,
         json.dumps(detail, ensure_ascii=False), streak))
    conn.commit()
    detail_txt = json.dumps(detail, ensure_ascii=False)
    alert = None
    if not alive and streak >= 2:
        alert = ("[hub 存活告警] claw(Reflection Agent) 连续 %d 次探测失败\n"
                 "时间: %s\n原因: %s" % (streak, ts, detail_txt))
    elif alive and prev is not None and int(prev[0]) == 0:
        alert = ("[hub 恢复通知] claw 已恢复\n时间: %s\n%s" % (ts, detail_txt))
    return {"alive": alive, "checked_at": ts, "fail_streak": streak,
            "detail": detail, "alert": alert}


def probe_dev(opts=None, now=None, ticker_path=None):
    """hermes-dev 本机存活探测（不走 SSH）。

    三条证据全过才判活：
      1. ticker 心跳文件可读且可解析
      2. 时间戳新鲜（age <= DEV_TICKER_STALE_SEC）
      3. pid 还在且 /proc/<pid>/cmdline 含 hermes（防 pid 复用）
    """
    path = ticker_path or (opts or {}).get("hermes_dev_ticker") or DEV_TICKER_PATH
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read().split()
    except OSError as e:
        return False, {"reason": "ticker_missing",
                       "error": "%s: %s" % (type(e).__name__, e), "path": path}
    try:
        ts = float(raw[0])
        pid = int(raw[1]) if len(raw) > 1 else 0
    except (ValueError, IndexError):
        return False, {"reason": "unparsable", "raw": " ".join(raw)[:120],
                       "path": path}
    ref = now or datetime.now(timezone.utc)
    age = int(ref.timestamp() - ts)
    detail = {"path": path, "ticker_ts": int(ts), "age_s": age, "pid": pid}
    if age > DEV_TICKER_STALE_SEC:
        detail["reason"] = "ticker_stale"
        return False, detail
    if pid <= 0:
        detail["reason"] = "no_pid"
        return False, detail
    ok, reason = _pid_is_hermes(pid)
    if not ok:
        detail["reason"] = reason
        return False, detail
    return True, detail


def _pid_is_hermes(pid):
    """pid 存在且 cmdline 含 hermes（防 pid 复用）；返回 (ok, reason)。"""
    if not os.path.isdir("/proc/%d" % pid):
        return False, "process_missing"
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            cmd = f.read().decode("utf-8", "replace").lower()
    except OSError:
        cmd = ""
    if "hermes" not in cmd:
        return False, "pid_not_hermes"
    return True, ""


def check_dev(conn, opts=None, now=None, ticker_path=None):
    """探测 + 落库 + 防抖告警（与 check_claw 同口径，agent='dev'）。"""
    alive, detail = probe_dev(opts, now=now, ticker_path=ticker_path)
    ts = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    prev = conn.execute(
        "SELECT alive, fail_streak FROM agent_health WHERE agent=? "
        "ORDER BY id DESC LIMIT 1", (DEV_AGENT,)).fetchone()
    streak = 0 if alive else (int(prev[1]) if prev else 0) + 1
    conn.execute(
        "INSERT INTO agent_health(agent,checked_at,alive,detail,fail_streak) "
        "VALUES(?,?,?,?,?)",
        (DEV_AGENT, ts, 1 if alive else 0,
         json.dumps(detail, ensure_ascii=False), streak))
    conn.commit()
    detail_txt = json.dumps(detail, ensure_ascii=False)
    alert = None
    if not alive and streak >= 2:
        alert = ("[hub 存活告警] hermes-dev 连续 %d 次探测失败\n"
                 "时间: %s\n原因: %s" % (streak, ts, detail_txt))
    elif alive and prev is not None and int(prev[0]) == 0:
        alert = ("[hub 恢复通知] hermes-dev 已恢复\n时间: %s\n%s" % (ts, detail_txt))
    return {"alive": alive, "checked_at": ts, "fail_streak": streak,
            "detail": detail, "alert": alert}

def latest(conn, agent=AGENT):
    row = conn.execute(
        "SELECT checked_at, alive, fail_streak, detail FROM agent_health "
        "WHERE agent=? ORDER BY id DESC LIMIT 1", (agent,)).fetchone()
    if not row:
        return None
    return {"checked_at": row[0], "alive": bool(row[1]),
            "fail_streak": int(row[2]), "detail": row[3]}


def notify_feishu(opts, text, runner=None):
    """告警走 dev 本机 Hermes 飞书 DM（不依赖被监控的 claw）。判退出码。"""
    runner = runner or _run
    targets = opts.get("health_alert_targets") or list(DEFAULT_TARGETS)
    cli = opts.get("hermes_cli", "/root/.local/bin/hermes")
    failed = []
    for t in targets:
        rc, out, err = runner([cli, "send", "--to", t, text])
        if rc != 0:
            reason = _clean_err(err)
            failed.append((t, rc, reason))
            log.error("health alert send failed target=%s rc=%s err=%s",
                      t, rc, reason)
    return failed
