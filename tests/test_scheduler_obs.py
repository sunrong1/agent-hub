from datetime import datetime, timedelta, timezone

from apscheduler.triggers.interval import IntervalTrigger

from hub import scheduler_obs


def test_record_success_updates_state(conn):
    t0 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    st, recovered = scheduler_obs.record(conn, "j1", scheduler_obs.OK,
                                         started_at=t0)
    assert st["last_success_at"].startswith("2026-12-08T10:00")
    assert st["consecutive_failures"] == 0
    assert st["total_runs"] == 1
    assert st["last_failure_at"] is None
    assert recovered is False


def test_record_failure_then_recovery(conn):
    t0 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    st, _ = scheduler_obs.record(conn, "j1", scheduler_obs.ERROR,
                                 started_at=t0, error="boom")
    assert st["consecutive_failures"] == 1
    assert st["last_failure_at"].startswith("2026-12-08T10:00")
    assert "boom" in st["last_error"]
    assert st["last_success_at"] is None
    st, recovered = scheduler_obs.record(conn, "j1", scheduler_obs.OK,
                                         started_at=t0 + timedelta(minutes=5))
    assert st["consecutive_failures"] == 0
    assert recovered is True
    assert st["total_failures"] == 1
    assert st["total_runs"] == 2


def test_timeout_is_a_failure_state(conn):
    t0 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    st, _ = scheduler_obs.record(conn, "j1", scheduler_obs.TIMEOUT,
                                 started_at=t0, error="timeout after 300s")
    assert st["consecutive_failures"] == 1
    assert "timeout" in st["last_error"]


def test_count_fires_interval():
    trig = IntervalTrigger(minutes=15)
    since = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    now = since + timedelta(minutes=45)
    assert scheduler_obs.count_fires(trig, since, now) == 3


def test_missed_runs_after_downtime(conn):
    """停摆 2 小时后补跑一次：应跑 8 次、实际 1 次 → 漏跑 7 次。"""
    trig = IntervalTrigger(minutes=15)
    t0 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    scheduler_obs.record(conn, "j1", scheduler_obs.OK, started_at=t0, trigger=trig)
    now = t0 + timedelta(hours=2)
    st, _ = scheduler_obs.record(conn, "j1", scheduler_obs.OK, started_at=now,
                                 trigger=trig)
    assert st["missed_runs"] == 7
    assert st["missed_total"] == 7


def test_missed_total_keeps_history_after_recovery(conn):
    trig = IntervalTrigger(minutes=15)
    t0 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    scheduler_obs.record(conn, "j1", scheduler_obs.OK, started_at=t0, trigger=trig)
    st, _ = scheduler_obs.record(conn, "j1", scheduler_obs.OK,
                                 started_at=t0 + timedelta(hours=2), trigger=trig)
    assert st["missed_total"] == 7
    # 恢复后新窗口重算为 0，但历史累计保留
    st, _ = scheduler_obs.record(conn, "j1", scheduler_obs.OK,
                                 started_at=t0 + timedelta(hours=2, minutes=15),
                                 trigger=trig)
    assert st["missed_runs"] == 0
    assert st["missed_total"] == 7
