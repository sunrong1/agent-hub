"""调度作业可观测：执行台账 + 三项运行指标。

背景：2026-12-06~12-08 hub 调度器静默两天，事后翻 journal 才发现周期任务停摆。
本模块给每个作业落一条执行记录，并在 scheduler_job_state 上维护：
  last_success_at       最近一次执行成功的时间（UTC）
  last_failure_at       最近一次执行失败（error / timeout）的时间
  last_error            最近一次错误摘要
  consecutive_failures  连续失败次数（达到阈值才告警，恢复时发通知）
  missed_runs           最近一次记账时"应跑未跑"的次数（成功一次即清零重算）
  missed_total          累计漏跑次数（历史保留，不因恢复而清零）
  total_runs/total_failures

missed 口径：窗口 = (last_success_at, now]；
  应触发次数 = 用作业自身 trigger 回算的触发点数；
  实际执行次数 = scheduler_job_runs 台账里落在窗口内的执行条数；
  两者之差 = 应跑未跑。
执行了但失败算 failure（consecutive_failures），不算 missed。

写库必须在事件循环线程（sqlite3 连接有线程亲和性，12-08 收割作业踩过）。
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

log = logging.getLogger("hub.scheduler_obs")

OK = "ok"
ERROR = "error"
TIMEOUT = "timeout"

TS_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _iso(ts=None):
    return (ts or datetime.now(timezone.utc)).strftime(TS_FMT)


def _parse(ts):
    if not ts:
        return None
    try:
        return datetime.strptime(ts, TS_FMT).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def get_state(conn, job_id):
    row = conn.execute("SELECT * FROM scheduler_job_state WHERE job_id=?",
                       (job_id,)).fetchone()
    return dict(row) if row else None


def snapshot(conn):
    rows = conn.execute("SELECT * FROM scheduler_job_state ORDER BY job_id").fetchall()
    return [dict(r) for r in rows]


def count_fires(trigger, since, now, limit=5000):
    """用作业自身 trigger 回算 (since, now] 内应触发次数。"""
    if trigger is None or since is None:
        return 0
    n = 0
    prev = since
    while n < limit:
        try:
            nxt = trigger.get_next_fire_time(prev, now)
        except Exception:
            break
        if nxt is None or nxt > now:
            break
        n += 1
        prev = nxt
    return n


def _window_start(conn, job_id, state):
    if state and state.get("last_success_at"):
        return state["last_success_at"], _parse(state["last_success_at"])
    row = conn.execute(
        "SELECT MIN(started_at) FROM scheduler_job_runs WHERE job_id=?",
        (job_id,)).fetchone()
    first = row[0] if row and row[0] else None
    return first, _parse(first)


def compute_missed(conn, job_id, trigger, now=None):
    """返回 (窗口内应跑未跑次数, 窗口内实际执行次数)。"""
    now = now or datetime.now(timezone.utc)
    st = get_state(conn, job_id)
    start_iso, since = _window_start(conn, job_id, st)
    if not since:
        return 0, 0
    expected = count_fires(trigger, since, now)
    actual = conn.execute(
        "SELECT COUNT(*) FROM scheduler_job_runs "
        "WHERE job_id=? AND started_at>? AND started_at<=?",
        (job_id, start_iso, _iso(now))).fetchone()[0]
    return max(0, expected - actual), actual


def record(conn, job_id, status, started_at=None, duration_ms=None, error=None,
           trigger=None, now=None):
    """写执行台账 + 更新作业状态。返回 (state, recovered)。"""
    started = started_at or datetime.now(timezone.utc)
    # now 缺省取 started：窗口右端是"本次运行的时刻"，不是墙钟。
    # 调用方若显式传 now（如补跑场景）则以传入值为准。
    now = now or started
    prev = get_state(conn, job_id)
    prev_fail = int(prev["consecutive_failures"]) if prev else 0
    prev_missed = int(prev["missed_runs"]) if prev else 0
    prev_total_missed = int(prev["missed_total"]) if prev else 0

    conn.execute(
        "INSERT INTO scheduler_job_runs(job_id,started_at,finished_at,status,error,"
        "duration_ms) VALUES(?,?,?,?,?,?)",
        (job_id, _iso(started), _iso(now), status, (error or "")[:500] or None,
         duration_ms))

    # 先落台账再算缺口：本次执行算作"实际执行"，避免把自己算成漏跑
    gap, _actual = compute_missed(conn, job_id, trigger, now=now)
    delta_missed = max(0, gap - prev_missed)

    ok = status == OK
    consecutive = 0 if ok else prev_fail + 1
    total_runs = (int(prev["total_runs"]) if prev else 0) + 1
    total_failures = (int(prev["total_failures"]) if prev else 0) + (0 if ok else 1)
    last_success = _iso(started) if ok else (prev["last_success_at"] if prev else None)
    last_failure = None if ok else _iso(started)
    last_error = None if ok else ((error or "")[:500] or None)
    missed_total = prev_total_missed + delta_missed

    conn.execute(
        "INSERT INTO scheduler_job_state(job_id,last_success_at,last_failure_at,"
        "last_error,consecutive_failures,missed_runs,missed_total,total_runs,"
        "total_failures,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(job_id) DO UPDATE SET "
        "last_success_at=excluded.last_success_at,"
        "last_failure_at=excluded.last_failure_at,"
        "last_error=excluded.last_error,"
        "consecutive_failures=excluded.consecutive_failures,"
        "missed_runs=excluded.missed_runs,"
        "missed_total=excluded.missed_total,"
        "total_runs=excluded.total_runs,"
        "total_failures=excluded.total_failures,"
        "updated_at=excluded.updated_at",
        (job_id, last_success, last_failure, last_error, consecutive, gap,
         missed_total, total_runs, total_failures, _iso(now)))
    conn.commit()
    return get_state(conn, job_id), (ok and prev_fail > 0)
