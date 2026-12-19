"""L5 观测层：告警出口的投递可靠性。

存在理由（2026-12-14 实测）：`service._notify` 原本是

    try:
        await asyncio.to_thread(health.notify_feishu, opts, text)
    except Exception:
        log.exception("job alert notify failed")

飞书 token 失效或网络断时，**告警凭空消失**，返回值（失败 target 列表）
被完全丢弃，而系统自以为在监控。本文件锁住三件事：

  1. 投递结果必须落 alert_log（成功与失败都留证）
  2. 通道失败必须能降级（飞书挂 → 试微信）
  3. 冷却去重必须持久化（不能是模块级全局——12-14 刚修的 cost_guard 就是
     模块级 `_last_alert_at = 0 + time.monotonic()`，重启后一小时内静默）
"""
from datetime import datetime, timedelta, timezone

import pytest

from hub import alerting


def _runner(fail=()):
    """模拟 hermes CLI：按 --to <channel> 判通道，fail 里的通道返回非 0。"""
    calls = []

    def runner(cmd):
        joined = " ".join(str(c) for c in cmd)
        calls.append(joined)
        for ch in fail:
            if "--to %s" % ch in joined or "-to %s" % ch in joined:
                return 1, "", "boom: session not ready"
        return 0, "ok", ""

    runner.calls = calls
    return runner


def test_delivered_alert_is_recorded(conn):
    r = alerting.send(conn, alerting.LEVEL_WARNING, "job:x", "标题", "正文",
                      runner=_runner())
    assert r["delivered"] is True
    assert "feishu" in r["channels"]

    row = conn.execute("SELECT * FROM alert_log ORDER BY id DESC LIMIT 1").fetchone()
    assert row["delivered"] == 1
    assert row["source"] == "job:x"
    assert row["level"] == "warning"
    assert row["error"] is None


def test_undelivered_alert_is_recorded_not_swallowed(conn):
    """核心用例：所有通道都失败时，必须留下 delivered=0 的可查证据。"""
    r = alerting.send(conn, alerting.LEVEL_CRITICAL, "job:y", "标题", "",
                      runner=_runner(fail=("feishu", "weixin")))
    assert r["delivered"] is False

    row = conn.execute("SELECT * FROM alert_log ORDER BY id DESC LIMIT 1").fetchone()
    assert row["delivered"] == 0
    assert "boom" in (row["error"] or ""), "失败原因必须落库，否则无从排查"

    # watchdog 靠这个接口发现「通道坏了」
    bad = alerting.undelivered(conn, since_hours=1)
    assert len(bad) == 1 and bad[0]["source"] == "job:y"


def test_channel_failover_feishu_down_weixin_ok(conn):
    """飞书挂但微信通 → 仍算送达（通道降级），但失败通道要留痕。"""
    r = alerting.send(conn, alerting.LEVEL_CRITICAL, "job:z", "标题",
                      runner=_runner(fail=("feishu",)))
    assert r["delivered"] is True
    assert "weixin" in r["channels"]
    assert any(c == "feishu" for c, _ in r["failed"])

    row = conn.execute("SELECT * FROM alert_log ORDER BY id DESC LIMIT 1").fetchone()
    assert row["delivered"] == 1
    assert "feishu" in (row["channels"] or "")


def test_cooldown_suppresses_repeat_but_stays_auditable(conn):
    """冷却期内不重复发送，但仍落一条 suppressed 记录（可审计，不是消失）。"""
    t0 = datetime.now(timezone.utc)
    kw = dict(dedup_key="job:repeat:failed", cooldown_s=3600, runner=_runner())

    r1 = alerting.send(conn, alerting.LEVEL_WARNING, "job:repeat", "第一次",
                       now=t0, **kw)
    assert r1["delivered"] is True and r1["suppressed"] is False

    r2 = alerting.send(conn, alerting.LEVEL_WARNING, "job:repeat", "第二次",
                       now=t0 + timedelta(minutes=10), **kw)
    assert r2["suppressed"] is True
    assert r2["delivered"] is True, "抑制不等于失败（没发 ≠ 发失败）"

    n = conn.execute("SELECT COUNT(*) FROM alert_log WHERE source='job:repeat'"
                     ).fetchone()[0]
    assert n == 2, "抑制的记录也要落库，否则无法区分「没发」和「没记录」"

    errs = [r["error"] for r in conn.execute(
        "SELECT error FROM alert_log WHERE source='job:repeat' ORDER BY id")]
    assert errs[-1] == "suppressed"


def test_cooldown_expires(conn):
    t0 = datetime.now(timezone.utc)
    kw = dict(dedup_key="job:expire:failed", cooldown_s=600, runner=_runner())
    alerting.send(conn, alerting.LEVEL_WARNING, "job:expire", "旧", now=t0, **kw)
    r = alerting.send(conn, alerting.LEVEL_WARNING, "job:expire", "新",
                      now=t0 + timedelta(minutes=11), **kw)
    assert r["suppressed"] is False, "超过冷却必须重新发送"


def test_cooldown_state_survives_process_restart(conn):
    """冷却状态必须在 kv_config 里，不能是模块级全局。

    这是 12-14 cost_guard 缺陷的同型问题：模块级 `_last_alert_at = 0.0`
    + `time.monotonic()`（开机秒数）→ 重启后 now(977) < cooldown(3600) →
    首次告警被判「冷却中」静默吞掉。冷却状态必须落库才能跨重启。
    """
    t0 = datetime.now(timezone.utc)
    alerting.send(conn, alerting.LEVEL_WARNING, "job:persist", "x",
                  dedup_key="job:persist:failed", cooldown_s=3600,
                  runner=_runner(), now=t0)

    row = conn.execute("SELECT value FROM kv_config WHERE key=?",
                       (alerting.COOLDOWN_KEY_PREFIX + "job:persist:failed",)
                       ).fetchone()
    assert row is not None, "冷却时间戳没落 kv_config，重启后告警会重复或静默"

    # 模拟「新进程」：模块级状态全丢，只剩库
    r = alerting.send(conn, alerting.LEVEL_WARNING, "job:persist", "x",
                      dedup_key="job:persist:failed", cooldown_s=3600,
                      runner=_runner(), now=t0 + timedelta(minutes=5))
    assert r["suppressed"] is True


def test_send_never_raises_when_all_channels_explode(conn):
    """通道抛异常不能掀掉告警主流程（否则作业本身会被告警拖挂）。"""
    def explode(cmd):
        raise OSError("hermes 不存在")

    r = alerting.send(conn, alerting.LEVEL_CRITICAL, "job:boom", "标题",
                      runner=explode)
    assert r["delivered"] is False
    row = conn.execute("SELECT error FROM alert_log ORDER BY id DESC LIMIT 1").fetchone()
    assert "OSError" in (row["error"] or "")


def test_stats_reports_delivery_rate(conn):
    alerting.send(conn, alerting.LEVEL_INFO, "a", "ok", runner=_runner())
    alerting.send(conn, alerting.LEVEL_INFO, "b", "bad",
                  runner=_runner(fail=("feishu", "weixin")))
    st = alerting.stats(conn, since_hours=24)
    assert st["total"] == 2
    assert st["delivered"] == 1
    assert st["undelivered"] == 1
    assert st["ok_rate"] == 0.5
