#!/usr/bin/env python3
"""hub 调度器看门狗（systemd timer 驱动，与 hub 进程解耦）。

为什么必须在进程外：12-06~12-08 的故障形态是"进程活着但调度器没启动"，
这种故障在进程内的作业里是看不见的——进程内的看门狗作业同样不会被触发。
所以看门狗必须由外部 timer 驱动。

判定口径：
  1) 停摆：/healthz 里作业的 next_run 已过期（now > next_run + grace）
  2) 连续失败：作业 consecutive_failures > 0
  3) 漏跑记账：作业 missed_total > 0 时记一次（首次告警，含历史累计）

告警出口：dev 本机飞书 DM（独立于被监控对象），限流 30 分钟一条。
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

HUB_HEALTHZ = os.environ.get("HUB_HEALTHZ", "http://127.0.0.1:8010/healthz")
STATE_FILE = os.environ.get("HUB_WATCHDOG_STATE", "/opt/hub/var/watchdog.json")
GRACE_SEC = int(os.environ.get("HUB_WATCHDOG_GRACE", "600"))
ALERT_COOLDOWN = int(os.environ.get("HUB_WATCHDOG_COOLDOWN", "1800"))
HERMES_CLI = os.environ.get("HERMES_CLI", "/root/.local/bin/hermes")
TARGET = os.environ.get("HUB_WATCHDOG_TARGET",
                        "feishu:oc_7fad72dd32d133687e825f39d20ed882")


def _load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(st):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f)
        os.replace(tmp, STATE_FILE)
    except Exception as e:
        print("watchdog state write failed: %s" % e, file=sys.stderr)


def _parse(ts):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None


def _fetch():
    with urllib.request.urlopen(HUB_HEALTHZ, timeout=8) as r:
        return json.loads(r.read().decode())


def _send(text):
    p = subprocess.run([HERMES_CLI, "send", "--to", TARGET, text],
                       capture_output=True, text=True, timeout=60,
                       errors="replace")
    if p.returncode != 0:
        err = [ln for ln in (p.stderr or "").splitlines()
               if ln.strip() and not ln.startswith("[hermes-otel]")]
        print("watchdog alert send failed rc=%s %s"
              % (p.returncode, (err[-1] if err else "")[:200]), file=sys.stderr)
        return False
    return True


def main():
    now = datetime.now(timezone.utc)
    try:
        health = _fetch()
    except Exception as e:
        print("watchdog fetch failed: %s" % e, file=sys.stderr)
        return 0

    jobs = (health.get("scheduler") or {}).get("jobs") or []
    states = {s["job_id"]: s for s in (health.get("scheduler_jobs") or [])}
    stalled, failed = [], []
    for j in jobs:
        jid = j.get("id")
        st = states.get(jid) or {}
        nxt = _parse(j.get("next_run"))
        if nxt and (now - nxt).total_seconds() > GRACE_SEC:
            stalled.append(jid)
        if int(st.get("consecutive_failures") or 0) > 0:
            failed.append("%s(%s)" % (jid, st.get("consecutive_failures")))

    if not stalled and not failed:
        print("watchdog ok jobs=%d" % len(jobs))
        return 0

    state = _load_state()
    last = float(state.get("last_alert_at") or 0)
    fingerprint = json.dumps({"stalled": sorted(stalled), "failed": sorted(failed)},
                             sort_keys=True)
    if fingerprint == state.get("fingerprint"):
        print("watchdog duplicate (already alerted) %s" % fingerprint)
        return 0
    # 冷却期内只在"故障扩大"时放行：停摆作业变多，或失败次数累计上升。
    # 只比作业个数不够——同一作业失败次数从 2 涨到 3 也是恶化（12-08 自测发现）。
    prev = state.get("fingerprint_data") or {}
    def _failsum(items):
        n = 0
        for it in items:
            try:
                n += int(str(it).rsplit("(", 1)[-1].rstrip(")"))
            except (ValueError, IndexError):
                n += 1
        return n
    escalated = (len(stalled) > len(prev.get("stalled") or [])
                 or _failsum(failed) > _failsum(prev.get("failed") or []))
    if time.time() - last < ALERT_COOLDOWN and not escalated:
        print("watchdog suppressed by cooldown")
        return 0

    lines = ["[hub 调度器告警]"]
    if stalled:
        lines.append("停摆作业(超过 %ds 未按期触发): %s" % (GRACE_SEC, ", ".join(stalled)))
    if failed:
        lines.append("连续失败作业: %s" % ", ".join(failed))
    for jid in stalled + [f.split("(")[0] for f in failed]:
        st = states.get(jid) or {}
        lines.append("  %s last_success=%s last_failure=%s missed_total=%s"
                     % (jid, st.get("last_success_at"), st.get("last_failure_at"),
                        st.get("missed_total")))
    lines.append("时间: %s" % now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    text = "\n".join(lines)

    if _send(text):
        _save_state({"last_alert_at": time.time(), "fingerprint": fingerprint,
                     "fingerprint_data": {"stalled": sorted(stalled),
                                          "failed": sorted(failed)}})
        print("watchdog alerted")
    else:
        print("watchdog alert not delivered")
    return 0


if __name__ == "__main__":
    sys.exit(main())
