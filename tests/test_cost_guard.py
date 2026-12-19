"""12-09 成本护栏回归。

背景：pytest 反复 spawn hermes CLI 造成 40 个并发 oneshot、单日 8731 万 cache_read，
而 scheduler_obs 完全看不到（作业本身 status=ok，烧钱的是被 spawn 的 CLI）。
"""
import asyncio
import inspect
from datetime import datetime, timedelta, timezone

import pytest

from hub import cost_guard
from hub.service import build_scheduler


def _iso(offset_min=0):
    return (datetime.now(timezone.utc) + timedelta(minutes=offset_min)).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z")


def _ins(conn, agent="hermes_dev", cr=1000, harvested_at=None, seq=0):
    harvested_at = harvested_at or _iso(0)
    conn.execute(
        "INSERT INTO model_calls(source, source_ref, agent, provider, model, "
        "prompt_tokens, completion_tokens, called_at, harvested_at, cache_read_tokens) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("test", "ref-%s-%d-%s" % (agent, seq, harvested_at), agent,
         "minimax-cn", "MiniMax-M3.1-Flash", 100, 50,
         harvested_at, harvested_at, cr))
    conn.commit()


@pytest.fixture(autouse=True)
def _reset_cooldown():
    cost_guard._last_alert_at = 0.0
    yield
    cost_guard._last_alert_at = 0.0


def test_normal_usage_is_ok(conn):
    for i in range(3):
        _ins(conn, cr=1000, seq=i)
    r = cost_guard.check(conn, {})
    assert r["status"] == "ok", r
    assert r["breaches"] == []
    assert r["stats"]["rows"] == 3


def test_row_flood_alerts(conn):
    """oneshot 风暴特征：窗口内行数暴涨。"""
    for i in range(20):
        _ins(conn, cr=1000, seq=i)
    pushed = []
    r = cost_guard.check(conn, {}, push=pushed.append)
    assert r["status"] == "alert", r
    assert any("行" in b for b in r["breaches"])
    assert pushed and "成本护栏" in pushed[0]


def test_cache_read_spike_alerts(conn):
    """行数不多但单行巨大（长会话累计快照）也要抓。"""
    _ins(conn, cr=9_000_000, seq=0)
    pushed = []
    r = cost_guard.check(conn, {}, push=pushed.append)
    assert r["status"] == "alert", r
    assert any("cache_read" in b for b in r["breaches"])


def test_old_rows_outside_window_are_ignored(conn):
    """必须按 harvested_at 划界，不能把窗口外的历史行算进来。"""
    for i in range(30):
        _ins(conn, cr=1_000_000, harvested_at=_iso(-120), seq=i)
    r = cost_guard.check(conn, {})
    assert r["status"] == "ok", r
    assert r["stats"]["rows"] == 0


def test_cooldown_suppresses_repeat_alert(conn):
    for i in range(20):
        _ins(conn, cr=1000, seq=i)
    pushed = []
    r1 = cost_guard.check(conn, {}, push=pushed.append)
    assert r1["status"] == "alert"
    r2 = cost_guard.check(conn, {}, push=pushed.append)
    assert r2["status"] == "alert_suppressed", r2
    assert len(pushed) == 1, "冷却期内不应重复推送"


def test_kill_orphans_is_off_by_default(conn):
    """熔断必须默认关闭 —— 自动杀进程风险高。"""
    for i in range(20):
        _ins(conn, cr=1000, seq=i)
    r = cost_guard.check(conn, {}, push=lambda t: None)
    assert r["killed_orphans"] == 0


def test_orphan_killer_only_targets_ppid1_runners():
    """熔断判据必须同时满足 PPID==1 + kernel runner，否则会误杀 gateway 的。"""
    src = inspect.getsource(cost_guard._kill_orphan_runners)
    assert 'ppid != 1' in src
    assert "hermes_kernel_runner" in src
    assert "os.kill" in src


def test_by_agent_splits_usage(conn):
    _ins(conn, agent="hermes_dev", cr=2_000_000, seq=0)
    _ins(conn, agent="hermes_claw", cr=1_000, seq=1)
    r = cost_guard.check(conn, {})
    agents = {a["agent"]: a for a in r["agents"]}
    assert "hermes_dev" in agents and "hermes_claw" in agents
    assert agents["hermes_dev"]["cache_read"] == 2_000_000


def test_cost_guard_job_is_registered():
    s = build_scheduler(None, "/tmp/x", {"nightly_catchup": False})
    assert s.get_job("cost_guard") is not None, "成本护栏作业没注册"


def test_cost_guard_job_does_not_await_sync_check(conn):
    """cost_guard.check 是同步函数（返回 dict），作业里 await 会 TypeError。

    12-09 实测生产故障：commit 90c5180 的 wiring 写了 await cost_guard.check，
    导致 cost_guard 作业每 15 分钟报
    "TypeError: object dict can't be used in 'await' expression"，
    护栏实际一直没生效 —— 而测试只查了作业注册、没实际跑作业，没抓到。

    2026-12-14 L3 重构：原断言靠 inspect.getsource 拆源码文本，作业搬到 jobs.py
    后必然失配。改为**真跑一次作业**——这正是上面那段教训要求的验证方式：
    行为断言不关心代码在哪，只关心跑起来对不对。
    """
    s = build_scheduler(conn, statedb_path="/nonexistent")
    job = s.get_job("cost_guard")
    assert job is not None, "成本护栏作业没注册"
    asyncio.run(job.func())
    st = conn.execute("SELECT * FROM scheduler_job_state "
                      "WHERE job_id='cost_guard'").fetchone()
    assert st is not None, "cost_guard 作业没落台账"
    assert st["last_success_at"] is not None, \
        "作业执行失败（极可能是 await 了同步 check）：%s" % st["last_error"]
    assert not st["last_error"], "check 返回 dict（同步），await 必然 TypeError"
