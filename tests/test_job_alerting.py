"""L5：作业失败告警的口径（severity 分级）。

背景（2026-12-13~14 实测）：`_tracked` 原本对所有作业统一「连续 2 次失败才告警」。
对 15 分钟的收割作业，这是 30 分钟，合理；但**周报一周只跑一次**，
「连续 2 次」= 两周 —— 等于永久静默。

12-13 23:10 周报因微信会话过期失败：
    consecutive_failures=1  <  alert_after=2   →  未触发告警
    scheduler_job_runs 里有完整 error 记录      →  但没人看
用户直到 12-14 都不知道上周的周报没收到。

修法：JobSpec.alert_severity —— cron/date（低频）默认 critical = 首次失败即告警。
低频作业不存在「等第二次」的意义，等到了就是已经丢了两期。
"""
import asyncio

import pytest

from hub import alerting, jobs, service


async def _boom(ctx):
    raise RuntimeError("iLink sendmessage session not ready: ret=-2")


@pytest.fixture
def delivered(monkeypatch):
    """拦截投递：返回成功，避免测试真的发飞书/SSH。"""
    sent = []
    monkeypatch.setattr(alerting, "_dispatch",
                        lambda opts, text, ch, runner=None: (sent.append(text) or ["feishu"], []))
    return sent


async def _run_once(conn, spec):
    s = service.build_scheduler(conn, "/nonexistent", {})
    await s.get_job(spec.id).func()


async def test_critical_job_alerts_on_first_failure(conn, monkeypatch, delivered):
    """cron 类作业首次失败必须告警（周报场景的回归锁）。"""
    spec = jobs.JobSpec("weekly_x", {"type": "cron", "hour": 23, "minute": 10}, _boom)
    monkeypatch.setattr(jobs, "JOBS", (spec,))
    assert spec.alert_severity == "critical", "cron 作业应自动推导为 critical"

    await _run_once(conn, spec)

    row = conn.execute("SELECT * FROM alert_log WHERE source='job:weekly_x' "
                       "ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None, "critical 作业首次失败没有告警 —— 这正是周报静默的根因"
    assert row["level"] == "critical"
    assert row["delivered"] == 1
    assert "iLink" in (row["body"] or ""), "告警正文必须带原始错误，否则无法判断怎么修"


async def test_interval_job_waits_for_threshold(conn, monkeypatch, delivered):
    """interval 类作业失败一次不告警（避免抖动刷屏），达到阈值才报。"""
    spec = jobs.JobSpec("fast_x", {"type": "interval", "minutes": 15}, _boom)
    monkeypatch.setattr(jobs, "JOBS", (spec,))
    assert spec.alert_severity == "normal"

    await _run_once(conn, spec)
    n1 = conn.execute("SELECT COUNT(*) FROM alert_log WHERE source='job:fast_x'"
                      ).fetchone()[0]
    assert n1 == 0, "高频作业首次失败不该立刻告警"

    await _run_once(conn, spec)
    row = conn.execute("SELECT * FROM alert_log WHERE source='job:fast_x' "
                       "ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None and row["level"] == "warning"
    assert "连续 2 次" in row["title"]


async def test_severity_can_be_overridden(conn, monkeypatch, delivered):
    """显式声明优先于自动推导（watchdog 自己就是 normal，不该首次失败即刷屏）。"""
    spec = jobs.JobSpec("x_job", {"type": "cron", "hour": 1, "minute": 0}, _boom,
                        severity="normal")
    assert spec.alert_severity == "normal"


async def test_recovery_sends_notification(conn, monkeypatch, delivered):
    """恢复要发通知：否则用户只看到「坏了」，不知道什么时候好了。"""
    state = {"fail": True}

    async def flaky(ctx):
        if state["fail"]:
            raise RuntimeError("boom")

    spec = jobs.JobSpec("flaky_job", {"type": "interval", "minutes": 15}, flaky)
    monkeypatch.setattr(jobs, "JOBS", (spec,))

    await _run_once(conn, spec)
    await _run_once(conn, spec)          # 连续 2 次 → 告警
    state["fail"] = False
    await _run_once(conn, spec)          # 恢复

    row = conn.execute("SELECT * FROM alert_log WHERE source='job:flaky_job' "
                       "AND title LIKE '%恢复%' ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None, "恢复后没有发恢复通知"
    assert row["level"] == "info"


async def test_alert_goes_through_alerting_with_ledger(conn, monkeypatch, delivered):
    """所有作业告警必须走 alerting 落台账，不许绕回 log.exception。

    12-14 之前的实现是 `await asyncio.to_thread(health.notify_feishu, ...)`
    + `except Exception: log.exception` —— 通道失败时告警凭空消失，
    且没有任何记录能证明「本该有一条告警」。
    """
    spec = jobs.JobSpec("ledger_job", {"type": "cron", "hour": 2, "minute": 0}, _boom)
    monkeypatch.setattr(jobs, "JOBS", (spec,))
    # 让投递真失败，验证失败也会留证
    monkeypatch.setattr(alerting, "_dispatch",
                        lambda opts, text, ch, runner=None: ([], [("feishu", "boom")]))

    await _run_once(conn, spec)

    row = conn.execute("SELECT * FROM alert_log WHERE source='job:ledger_job' "
                       "ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None, "投递失败时也必须落台账"
    assert row["delivered"] == 0
    assert "boom" in (row["error"] or "")
