"""成本护栏：检测 token 异常增速并告警（可选熔断）。

12-09 实测教训：pytest 反复 spawn hermes CLI 造成 40 个并发 oneshot、
单日 8731 万 cache_read。**scheduler_obs 看不到这个** —— 它只观测 hub 自己的
作业是否成功，而烧钱的是被 spawn 出去的 hermes CLI（作业本身 status=ok）。
所以单独加一道护栏：按 harvest 窗口统计新增用量，超阈值推飞书。

统计口径（重要）：护栏按 called_at（实际发生时间）划窗，不用 harvested_at。
12-08 16:42 之前的历史行没有 cache_read_tokens（旧采集器只抄 input/output），
混算会把新老口径搅在一起。
"""
import logging
import os
import signal
import time
from datetime import datetime, timedelta, timezone

log = logging.getLogger("hub.cost_guard")

DEFAULT_MINUTES = 15
DEFAULT_MAX_ROWS = 8
DEFAULT_MAX_CACHE_READ = 5_000_000
DEFAULT_COOLDOWN_S = 3600

_LAST_ALERT_KEY = "cost_guard_last_alert_at"


def _load_last_alert_at(conn):
    """上次告警的墙钟时间；None 表示从未告警。

    2026-12-14 修：原实现是模块级 `_last_alert_at = 0.0` + time.monotonic()。
    两个真缺陷：
      1) monotonic 是开机秒数，机器重启后早期 now 可能 < cooldown(3600)，
         首次告警会被误判为「冷却中」静默吞掉 —— 重启后一小时内护栏哑火；
      2) 进程内存状态不进事实库，多进程各算各的、重启即丢，违反 EGP §5。
    改为墙钟 + kv_config 单一存储；「从未告警」用 None 显式表达，首次必告警。
    """
    try:
        row = conn.execute("SELECT value FROM kv_config WHERE key=?",
                           (_LAST_ALERT_KEY,)).fetchone()
        if not row:
            return None
        return float(row["value"])
    except Exception:
        log.exception("cost_guard: 读冷却状态失败，按从未告警处理（宁可多报不可静默）")
        return None


def _save_last_alert_at(conn, ts):
    try:
        conn.execute(
            "INSERT OR REPLACE INTO kv_config(key,value,updated_at) "
            "VALUES(?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))",
            (_LAST_ALERT_KEY, repr(float(ts))))
        conn.commit()
    except Exception:
        log.exception("cost_guard: 持久化冷却状态失败")


def _since(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime(
        "%Y-%m-%dT%H:%M:%S")


def window_stats(conn, minutes=DEFAULT_MINUTES):
    """最近 N 分钟新增的 model_calls（按 harvested_at 划界）。"""
    row = conn.execute(
        "SELECT COUNT(*) n, "
        "SUM(COALESCE(cache_read_tokens,0)) cr, "
        "SUM(COALESCE(prompt_tokens,0)) p, "
        "SUM(COALESCE(completion_tokens,0)) c "
        "FROM model_calls WHERE called_at >= ?", (_since(minutes),)).fetchone()
    return {"rows": row[0] or 0, "cache_read": row[1] or 0,
            "prompt": row[2] or 0, "completion": row[3] or 0}


def by_agent(conn, minutes=DEFAULT_MINUTES):
    rows = conn.execute(
        "SELECT agent, COUNT(*) n, SUM(COALESCE(cache_read_tokens,0)) cr "
        "FROM model_calls WHERE called_at >= ? GROUP BY agent ORDER BY cr DESC",
        (_since(minutes),)).fetchall()
    return [{"agent": r[0], "rows": r[1], "cache_read": r[2] or 0} for r in rows]


def _kill_orphan_runners():
    """熔断：清理 PPID=1 的 hermes kernel runner 孤儿。

    判据必须同时满足 PPID==1（父进程已死）且 cmdline 含 hermes_kernel_runner，
    否则会误杀 gateway 自己正在用的 runner（那些 PPID=gateway）。
    返回杀掉的进程数。
    """
    killed = 0
    try:
        names = os.listdir("/proc")
    except OSError:
        return 0
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % name, "rb") as f:
                stat = f.read().decode(errors="replace")
            # stat 格式: pid (comm) state ppid ...  —— comm 可能含空格/括号，从右侧切
            after = stat.rsplit(")", 1)[1].split()
            state, ppid = after[0], int(after[1])
            if ppid != 1 or state == "Z":
                continue
            with open("/proc/%s/cmdline" % name, "rb") as f:
                cmdline = f.read().decode(errors="replace")
            if "hermes_kernel_runner" not in cmdline:
                continue
            os.kill(int(name), signal.SIGKILL)
            killed += 1
        except (OSError, PermissionError, ValueError, IndexError):
            continue
    return killed


def check(conn, opts=None, push=None):
    """检查窗口用量；超阈值则告警（冷却期内不重复推）。

    opts:
      cost_guard_minutes          统计窗口（默认 15）
      cost_guard_max_rows         窗口内新增行数上限（默认 8）
      cost_guard_max_cache_read   窗口内 cache_read 上限（默认 500 万）
      cost_guard_cooldown_s       告警冷却（默认 3600）
      cost_guard_kill_orphans     True 时熔断清理孤儿 runner（默认 False）
    """
    opts = opts or {}
    from hub import tunables
    minutes = int(opts.get("cost_guard_minutes", DEFAULT_MINUTES))
    # P1 动态策略参数：kv_config 的 tunable:* 优先，其次 opts/env，再次代码默认
    max_rows = tunables.get(conn, "cost_guard.max_rows",
                            opts.get("cost_guard_max_rows", DEFAULT_MAX_ROWS))
    max_cr = tunables.get(conn, "cost_guard.max_cache_read",
                          opts.get("cost_guard_max_cache_read", DEFAULT_MAX_CACHE_READ))
    cooldown = tunables.get(conn, "cost_guard.cooldown_s",
                            opts.get("cost_guard_cooldown_s", DEFAULT_COOLDOWN_S))

    st = window_stats(conn, minutes)
    breaches = []
    if st["rows"] > max_rows:
        breaches.append("新增 %d 行 > 阈值 %d" % (st["rows"], max_rows))
    if st["cache_read"] > max_cr:
        breaches.append("cache_read %d > 阈值 %d" % (st["cache_read"], max_cr))

    result = {"status": "ok", "minutes": minutes, "stats": st,
              "breaches": breaches, "agents": by_agent(conn, minutes),
              "killed_orphans": 0}

    if not breaches:
        return result

    killed = 0
    if opts.get("cost_guard_kill_orphans"):
        killed = _kill_orphan_runners()
    result["killed_orphans"] = killed

    now = time.time()
    last = _load_last_alert_at(conn)
    if last is not None and now - last < cooldown:
        result["status"] = "alert_suppressed"
        log.warning("cost guard 命中但冷却中: %s", breaches)
        return result

    _save_last_alert_at(conn, now)
    result["status"] = "alert"
    lines = ["[成本护栏] 最近 %d 分钟 token 用量异常" % minutes]
    lines += ["- " + b for b in breaches]
    lines.append("- 窗口合计: rows=%d cache_read=%d prompt=%d completion=%d" % (
        st["rows"], st["cache_read"], st["prompt"], st["completion"]))
    for a in result["agents"]:
        lines.append("- %s: rows=%d cache_read=%d" % (
            a["agent"], a["rows"], a["cache_read"]))
    if killed:
        lines.append("- 已熔断清理孤儿 runner: %d 个" % killed)
    text = "\n".join(lines)
    log.warning("cost guard alert: %s", breaches)

    if push is not None:
        try:
            import asyncio
            if asyncio.iscoroutinefunction(push):
                asyncio.get_event_loop().create_task(push(text))
            else:
                push(text)
        except Exception:
            log.exception("cost guard 推送失败")
    result["text"] = text
    return result
