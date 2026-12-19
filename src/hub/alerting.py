"""L5 观测层：统一告警出口。

存在理由（2026-12-14 审计）：
  告警原本分散在三个地方各自为政 —— `service._tracked` 直接调 `health.notify_feishu`、
  `cost_guard` 自己拼文本、`health.check_claw` 自己判 streak。三处都有同一个洞：

      except Exception:
          log.exception("notify failed")     # 或 pass

  告警通道失败 → 只落一行日志 → 没人会去看日志 → **告警静默消失，而你以为在监控**。
  这比「没有告警」更危险，因为它伪造了安全感。

本模块的做法：
  1. 所有告警走 `send()` 一个出口，**投递结果落 alert_log 表**（可查、可统计）
  2. 去重冷却状态落 kv_config（不用模块级全局——12-14 刚修的 cost_guard 就是
     模块级 `_last_alert_at = 0 + time.monotonic()` 导致重启后一小时内静默）
  3. 通道全失败时**不递归告警**（会风暴），只落库 delivered=0；
     由 `watchdog` 作业巡检这些记录来暴露「通道坏了」——两级结构，天然防递归
  4. 通道可降级：飞书失败自动试微信（两个通道同时挂才算投递失败）

线程约定：本模块会被 async 作业在事件循环线程调用，内部用 `asyncio.to_thread`
包同步 subprocess；DB 写入留在调用线程。
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

log = logging.getLogger("hub.alerting")

LEVEL_CRITICAL = "critical"
LEVEL_WARNING = "warning"
LEVEL_INFO = "info"

DEFAULT_COOLDOWN_S = 3600
COOLDOWN_KEY_PREFIX = "alert_cooldown:"

# 通道优先级：飞书在 dev 本机，不依赖被监控对象（规约 22），首选。
# 微信需经 claw Hermes，claw 挂时不可用，仅作降级。
DEFAULT_CHANNELS = ("feishu", "weixin")


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_cooldown(conn, key):
    row = conn.execute("SELECT value FROM kv_config WHERE key=?",
                       (COOLDOWN_KEY_PREFIX + key,)).fetchone()
    if not row:
        return None
    try:
        return datetime.strptime(row["value"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _write_cooldown(conn, key, ts):
    conn.execute(
        "INSERT OR REPLACE INTO kv_config(key,value) VALUES(?,?)",
        (COOLDOWN_KEY_PREFIX + key, ts.strftime("%Y-%m-%dT%H:%M:%SZ")))
    conn.commit()


def _in_cooldown(conn, key, cooldown_s, now):
    if not key or cooldown_s <= 0:
        return False
    last = _read_cooldown(conn, key)
    return bool(last and (now - last) < timedelta(seconds=cooldown_s))


def _dispatch(opts, text, channels, runner=None):
    """按通道顺序投递，返回 (ok_channels, failures)。第一个成功不短路——全试。"""
    from hub import health

    ok, failed = [], []
    for ch in channels:
        try:
            if ch == "feishu":
                res = health.notify_feishu(opts, text, runner=runner)
                if res:
                    failed.append(("feishu", res))
                else:
                    ok.append("feishu")
            elif ch == "weixin":
                from hub import report
                report.push_weixin(opts, text, runner=runner)
                ok.append("weixin")
            else:
                failed.append((ch, "unknown channel"))
        except Exception as e:  # 通道异常不得掀掉告警主流程
            failed.append((ch, "%s: %s" % (type(e).__name__, e)))
    return ok, failed


def _record(conn, ts, level, source, dedup_key, title, body, ok, failed, err):
    """落一条 alert_log。落库失败不上抛——告警优先于记账，但必须留痕。"""
    try:
        conn.execute(
            "INSERT INTO alert_log(created_at,level,source,dedup_key,title,body,"
            "channels,delivered,error) VALUES(?,?,?,?,?,?,?,?,?)",
            (ts, level, source, dedup_key, title, body,
             ",".join(list(ok) + [c for c, _ in failed]),
             1 if ok else 0, err))
        conn.commit()
    except Exception:
        log.exception("alert_log write failed source=%s delivered=%s", source, bool(ok))


def _mark_suppressed(conn, ts, level, source, dedup_key, title, body):
    """冷却期内的记录也要落库：否则无法区分「没发」和「没记录」。"""
    try:
        conn.execute(
            "INSERT INTO alert_log(created_at,level,source,dedup_key,title,body,"
            "channels,delivered,error) VALUES(?,?,?,?,?,?,?,?,?)",
            (ts, level, source, dedup_key, title, body, "", 1, "suppressed"))
        conn.commit()
    except Exception:
        log.exception("alert_log write failed (suppressed) source=%s", source)


def _finish(conn, now, ts, level, source, dedup_key, title, body, ok, failed):
    """投递完成后的记账与返回值（两版 send 共用）。"""
    delivered = bool(ok)
    err = None
    if not delivered:
        err = "; ".join("%s: %s" % (c, str(r)[:180]) for c, r in failed)[:500]
        # 不递归告警（会风暴）：只落库 + error 日志，由 watchdog 巡检 delivered=0 暴露
        log.error("ALERT UNDELIVERED source=%s title=%s error=%s", source, title, err)
    _record(conn, ts, level, source, dedup_key, title, body, ok, failed, err)
    if delivered and dedup_key:
        _write_cooldown(conn, dedup_key, now)
    return {"delivered": delivered, "suppressed": False,
            "channels": list(ok), "failed": failed}


def _begin(conn, dedup_key, cooldown_s, now, ts, level, source, title, body):
    """冷却检查（可能在主线程或测试线程）。返回 True 表示已抑制并落库。"""
    if _in_cooldown(conn, dedup_key, cooldown_s, now):
        log.info("alert suppressed by cooldown: %s / %s", source, dedup_key)
        _mark_suppressed(conn, ts, level, source, dedup_key, title, body)
        return True
    return False


def send(conn, level, source, title, body="", *, dedup_key=None,
         cooldown_s=DEFAULT_COOLDOWN_S, channels=None, opts=None, runner=None,
         now=None):
    """同步版：发一条告警并落台账。返回 dict：

        {"delivered": bool, "suppressed": bool, "channels": [...], "failed": [...]}

    设计要点：
      · `suppressed=True` 表示命中冷却，**已落库**但不重复发送（可审计）
      · `delivered=False` 且非 suppressed = 真投递失败，由 watchdog 巡检暴露
      · 落库失败不影响投递（告警优先于记账），但会 log.error

    注意：本函数会**阻塞**在 subprocess 上（hermes send 最长数十秒）。
    在 async 代码里请用 `send_async()`，否则会卡住事件循环。
    """
    now = now or datetime.now(timezone.utc)
    channels = tuple(channels or DEFAULT_CHANNELS)
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    if _begin(conn, dedup_key, cooldown_s, now, ts, level, source, title, body):
        return {"delivered": True, "suppressed": True, "channels": [], "failed": []}

    text = title if not body else "%s\n%s" % (title, body)
    ok, failed = _dispatch(opts or {}, text, channels, runner=runner)
    return _finish(conn, now, ts, level, source, dedup_key, title, body, ok, failed)


async def send_async(conn, level, source, title, body="", *, dedup_key=None,
                     cooldown_s=DEFAULT_COOLDOWN_S, channels=None, opts=None,
                     runner=None, now=None):
    """async 版：投递丢到 threadpool，**DB 操作留在调用线程**。

    为什么必须区分：sqlite3 连接有线程亲和性（12-08 收割作业跨线程踩过）。
    所以不能简单 `to_thread(send, conn, ...)` —— 那会把 DB 写带到别的线程。
    这里只把「等 subprocess」这段阻塞丢出去，前后两次 DB 操作仍在事件循环线程。
    """
    now = now or datetime.now(timezone.utc)
    channels = tuple(channels or DEFAULT_CHANNELS)
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    if _begin(conn, dedup_key, cooldown_s, now, ts, level, source, title, body):
        return {"delivered": True, "suppressed": True, "channels": [], "failed": []}

    text = title if not body else "%s\n%s" % (title, body)
    ok, failed = await asyncio.to_thread(
        _dispatch, opts or {}, text, channels, runner)
    return _finish(conn, now, ts, level, source, dedup_key, title, body, ok, failed)


def undelivered(conn, since_hours=24, limit=20):
    """最近 N 小时内投递失败的告警（watchdog 用）。"""
    since = (datetime.now(timezone.utc) - timedelta(hours=since_hours)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        "SELECT created_at, level, source, title, error FROM alert_log "
        "WHERE delivered=0 AND created_at>=? ORDER BY id DESC LIMIT ?",
        (since, limit)).fetchall()
    return [dict(r) for r in rows]


def stats(conn, since_hours=24):
    """投递成功率概览（healthz 用）。"""
    since = (datetime.now(timezone.utc) - timedelta(hours=since_hours)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    row = conn.execute(
        "SELECT COUNT(*), SUM(delivered), SUM(delivered=0) FROM alert_log "
        "WHERE created_at>=?", (since,)).fetchone()
    total = int(row[0] or 0)
    ok = int(row[1] or 0)
    bad = int(row[2] or 0)
    return {"total": total, "delivered": ok, "undelivered": bad,
            "ok_rate": round(ok / total, 3) if total else None}
