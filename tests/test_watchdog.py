"""L5 观测层：watchdog 反向巡检。

`_tracked` 只在「作业真的跑起来并失败」时告警。三类故障能绕过它：

  1. 告警通道自己坏了 —— 所有告警静默消失，系统自以为在监控
  2. 作业根本没跑 —— 进程卡死 / scheduler 停摆 / misfire 吞掉，连失败记录都没有
  3. 失败后长期未恢复 —— 只在失败当次告警一次，之后若被冷却吞掉就再没人提

watchdog 的判据刻意只看一个量：**最近一次成功距今多久**。它同时覆盖 2 和 3
（失败不会更新 last_success_at），不需要分别判断，也不会因为错误文案变化而漏报。
"""
from datetime import datetime, timedelta, timezone

import pytest

from hub import alerting, jobs


class _Capture:
    """拦截 _dispatch：记录发送内容，并报告投递成功（不然冷却不生效、会连环告警）。"""

    def __init__(self):
        self.sent = []

    def __call__(self, *a, **kw):
        self.sent.append(a)
        return (["feishu"], [])


@pytest.fixture
def capture(monkeypatch):
    c = _Capture()
    monkeypatch.setattr(alerting, "_dispatch", c)
    # 只留两条作业，避免受真实注册表变动影响
    monkeypatch.setattr(jobs, "JOBS", (
        jobs.JobSpec("fast_job", {"type": "interval", "minutes": 15},
                     jobs.harvest_hermes, stale_after_minutes=45),
        jobs.JobSpec("daily_job", {"type": "cron", "hour": 22, "minute": 0},
                     jobs.harvest_hermes, stale_after_minutes=1800),
    ))
    return c


def _ctx(conn):
    return jobs.JobContext(conn=conn, opts={"health_alert_targets": ["x"]},
                           db_path="")


def _seed_state(conn, job_id, *, last_success_at=None, total_runs=5,
                last_error=None, consecutive_failures=0):
    conn.execute(
        "INSERT OR REPLACE INTO scheduler_job_state(job_id,last_success_at,"
        "last_failure_at,last_error,consecutive_failures,missed_runs,missed_total,"
        "total_runs,total_failures,updated_at) VALUES(?,?,?,?,?,0,0,?,0,?)",
        (job_id, last_success_at, last_success_at, last_error,
         consecutive_failures, total_runs, last_success_at))
    conn.commit()


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


async def test_detects_stale_job(conn, capture):
    """作业 2 小时没成功、阈值 45 分钟 → 必须报陈旧。"""
    old = _iso(datetime.now(timezone.utc) - timedelta(hours=2))
    _seed_state(conn, "fast_job", last_success_at=old,
                last_error="RuntimeError: boom", consecutive_failures=3)

    r = await jobs.watchdog(_ctx(conn))

    assert any("stale:fast_job" in f for f in r["findings"]), r["findings"]
    row = conn.execute("SELECT * FROM alert_log WHERE source='watchdog' "
                       "ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None, "陈旧作业没有落告警"
    assert row["delivered"] == 1
    assert "boom" in (row["body"] or ""), "告警正文要带最近错误，便于直接定位"


async def test_healthy_job_produces_no_alert(conn, capture):
    now = _iso(datetime.now(timezone.utc))
    _seed_state(conn, "fast_job", last_success_at=now)
    _seed_state(conn, "daily_job", last_success_at=now)

    r = await jobs.watchdog(_ctx(conn))
    assert r["findings"] == []
    assert conn.execute("SELECT COUNT(*) FROM alert_log").fetchone()[0] == 0


async def test_never_run_job_is_not_stale(conn, capture):
    """刚注册还没跑过的作业不算陈旧（否则每次部署都会误报一屏）。"""
    _seed_state(conn, "fast_job", last_success_at=None, total_runs=0)

    r = await jobs.watchdog(_ctx(conn))
    assert r["findings"] == [], "从未跑过的作业被判陈旧，会污染部署后的首轮巡检"


async def test_detects_undelivered_alerts(conn, capture):
    """告警通道故障：alert_log 里有 delivered=0 → watchdog 必须报「告警的告警」。

    直接造台账而非调 send：本用例的 capture fixture 已把 _dispatch 替换成
    「必定成功」，用它无法表达「投递失败」这个前提。
    """
    ts = _iso(datetime.now(timezone.utc))
    conn.execute(
        "INSERT INTO alert_log(created_at,level,source,dedup_key,title,body,"
        "channels,delivered,error) VALUES(?,?,?,?,?,?,?,?,?)",
        (ts, "warning", "job:x", None, "送不出去的告警", "", "feishu,weixin",
         0, "feishu: boom; weixin: boom"))
    now = _iso(datetime.now(timezone.utc))
    _seed_state(conn, "fast_job", last_success_at=now)
    conn.commit()

    r = await jobs.watchdog(_ctx(conn))

    assert any("undelivered" in f for f in r["findings"]), r["findings"]
    row = conn.execute("SELECT title FROM alert_log WHERE source='watchdog' "
                       "ORDER BY id DESC LIMIT 1").fetchone()
    assert "告警通道故障" in row["title"]


async def test_watchdog_dedups_itself(conn, capture):
    """连续巡检同一故障不应刷屏：冷却期内只落一条 suppressed。"""
    old = _iso(datetime.now(timezone.utc) - timedelta(hours=2))
    _seed_state(conn, "fast_job", last_success_at=old)

    await jobs.watchdog(_ctx(conn))
    await jobs.watchdog(_ctx(conn))
    await jobs.watchdog(_ctx(conn))

    total = conn.execute("SELECT COUNT(*) FROM alert_log").fetchone()[0]
    real = conn.execute("SELECT COUNT(*) FROM alert_log WHERE error IS NOT "
                        "'suppressed'").fetchone()[0]
    assert total == 3
    assert real == 1, "三次巡检应只有一次真发送，其余进冷却"
