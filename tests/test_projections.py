"""L4 事实层：投影（权威源 -> 外部文件）的渲染、唯一写出口、校验与重建。

核心命题：外部文件（claw:/root/today-plan.txt）不是状态，只是 `plans` 表的派生视图。
因此必须同时满足三件事，否则它就是第二个权威源：
  1. 渲染只读权威源（approved_json），不在渲染时写库；
  2. 删掉/覆盖/写坏文件后能 rebuild 出来，且结果与权威源逐字节一致；
  3. 漂移会被发现（verify 逐字节比对），并被 projection_guard 自动重建 + 告警。
"""
import asyncio
import base64
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from hub import alerting, jobs, plans, projections

CST = timezone(timedelta(hours=8))


def _today():
    return datetime.now(CST).strftime("%Y-%m-%d")


def _tomorrow():
    return (datetime.now(CST) + timedelta(days=1)).strftime("%Y-%m-%d")


class _Proc:
    def __init__(self, rc=0, out=""):
        self.returncode = rc
        self.stdout = out


class _Recorder:
    """fake executor：记录 ssh 命令；可配置 rc / stdout / 抛异常。"""

    def __init__(self, rc=0, out="", raises=None, out_by_cat=None):
        self.calls = []
        self.rc = rc
        self.out = out
        self.raises = raises
        self.out_by_cat = out_by_cat

    async def __call__(self, cmd):
        self.calls.append(cmd)
        if self.raises is not None:
            raise self.raises
        if self.out_by_cat is not None and cmd[-1].startswith("cat "):
            return _Proc(self.rc, self.out_by_cat)
        return _Proc(self.rc, self.out)


def _seed_draft(conn, plan_date):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks','[]')")
    conn.commit()
    plans.save_plan(conn, plan_date,
                    {"fixed_blocks": [], "tasks": [{"title": "投递NVIDIA", "start": "08:00"}]},
                    generated_by="test")


def _seed_approved(conn, plan_date=None):
    d = plan_date or _today()
    _seed_draft(conn, d)
    plans.approve_plan(conn, d)
    return d


# ---------------------------------------------------------------- 渲染

def test_render_requires_approved(conn):
    """严格批准制：draft 不产出投影（返回 None 表示无可用权威源，不是故障）。"""
    _seed_draft(conn, _tomorrow())
    assert projections.render_today_plan(conn) is None
    plans.approve_plan(conn, _tomorrow())
    text = projections.render_today_plan(conn)
    assert text and "投递NVIDIA" in text and "任务时间块" in text


def test_render_explicit_date(conn):
    """批准即写（显式 plan_date）只认那一行；巡检（无 date）只认今天/明天。"""
    _seed_approved(conn, "2026-12-11")
    assert projections.render_today_plan(conn, plan_date="2026-12-11")
    assert projections.render_today_plan(conn) is None


def test_render_reads_approved_json_with_edits(conn):
    """权威源是 approved_json：批准时带 edits 的修改必须体现在投影里。"""
    d = _today()
    _seed_draft(conn, d)
    plans.approve_plan(conn, d, edits={"tasks": [{"title": "改后的事", "start": "09:00"}]})
    text = projections.render_today_plan(conn)
    assert "改后的事" in text and "投递NVIDIA" not in text


def test_render_prefers_later_approved_day(conn):
    """今天和明天都批准时取较晚的（22:15 定稿的是明天，跨零点无需换行）。"""
    _seed_approved(conn, _today())
    _seed_draft(conn, _tomorrow())
    plans.approve_plan(conn, _tomorrow(), edits={"tasks": [{"title": "明天的事", "start": "10:00"}]})
    text = projections.render_today_plan(conn)
    assert "明天的事" in text


# ---------------------------------------------------------------- 写（唯一出口）

async def test_push_writes_exact_bytes_and_is_idempotent(conn):
    _seed_approved(conn, _today())
    want = projections.render_today_plan(conn)
    ex = _Recorder()
    r = await projections.push(conn, "claw_today_plan",
                               opts={"claw_ssh": "root@claw.test"}, executor=ex)
    assert r["ok"] and r["written"] and not r["unchanged"]
    assert len(ex.calls) == 1
    remote = ex.calls[0][-1]
    assert "today-plan.txt" in remote and "base64 -d" in remote
    m = re.search(r"printf %s ([A-Za-z0-9+/=]+) ", remote)
    assert m, "远端命令里找不到 base64 负载: %s" % remote
    assert base64.b64decode(m.group(1)).decode("utf-8") == want, "传输内容与权威源渲染不一致"

    st = [dict(x) for x in projections.state(conn) if x["id"] == "claw_today_plan"][0]
    assert st["target"] == "claw:/root/today-plan.txt"
    assert st["last_ok"] == 1
    assert st["content_hash"] == hashlib.sha256(want.encode()).hexdigest()[:16]

    # 幂等：同内容再 push 不碰远端
    r2 = await projections.push(conn, "claw_today_plan",
                                opts={"claw_ssh": "root@claw.test"}, executor=ex)
    assert r2["ok"] and r2["unchanged"] and not r2["written"]
    assert len(ex.calls) == 1

    # force：重建语义，无视缓存 hash
    r3 = await projections.push(conn, "claw_today_plan",
                                opts={"claw_ssh": "root@claw.test"}, executor=ex, force=True)
    assert r3["written"] and len(ex.calls) == 2


async def test_push_no_source_skips_without_touching_remote(conn):
    _seed_draft(conn, _today())  # 只有 draft
    ex = _Recorder()
    r = await projections.push(conn, "claw_today_plan", executor=ex)
    assert r["ok"] and r["skipped"] == "no_source"
    assert ex.calls == []
    assert projections.state(conn) == []


async def test_push_failure_is_recorded_not_faked(conn):
    _seed_approved(conn, _today())
    ex = _Recorder(rc=255)
    r = await projections.push(conn, "claw_today_plan",
                               opts={"claw_ssh": "root@claw.test"}, executor=ex)
    assert r["ok"] is False and r["written"] is False
    assert "exit 255" in r["error"]
    st = [dict(x) for x in projections.state(conn) if x["id"] == "claw_today_plan"][0]
    assert st["last_ok"] == 0 and "exit 255" in st["last_error"]

    class _Boom:
        async def __call__(self, cmd):
            raise ConnectionError("ssh gone")

    r2 = await projections.push(conn, "claw_today_plan", opts={"claw_ssh": "root@claw.test"},
                                executor=_Boom(), force=True)
    assert r2["ok"] is False and "ConnectionError" in r2["error"]


async def test_push_fails_closed_when_host_not_configured(conn):
    """未配置 claw_ssh 时不猜目标主机：宁可报错也不写生产（12-14 测试污染事故）。"""
    _seed_approved(conn, _today())
    ex = _Recorder()
    r = await projections.push(conn, "claw_today_plan", executor=ex)
    assert r["ok"] is False and "未配置 claw_ssh" in r["error"]
    assert ex.calls == [], "未配置主机却发起了 ssh 调用"
    st = [dict(x) for x in projections.state(conn) if x["id"] == "claw_today_plan"][0]
    assert st["last_ok"] == 0 and "未配置" in st["last_error"]


def test_verify_fails_closed_when_host_not_configured(conn):
    _seed_approved(conn, _today())
    ex = _Recorder(out="x")
    r = asyncio_run(projections.verify(conn, "claw_today_plan", executor=ex))
    assert r["ok"] is False and "未配置 claw_ssh" in r["error"] and ex.calls == []


# ---------------------------------------------------------------- 校验 / 重建

async def test_verify_detects_drift_and_match(conn):
    _seed_approved(conn, _today())
    want = projections.render_today_plan(conn)

    ok_ex = _Recorder(out=want)
    r = await projections.verify(conn, "claw_today_plan",
                                 opts={"claw_ssh": "root@claw.test"}, executor=ok_ex)
    assert r["ok"] and r["drift"] is False and r["expected"] == r["actual"]
    st = [dict(x) for x in projections.state(conn) if x["id"] == "claw_today_plan"][0]
    assert st["drift"] == 0 and st["verified_at"]

    bad_ex = _Recorder(out="12-07 的旧计划")
    r2 = await projections.verify(conn, "claw_today_plan",
                                  opts={"claw_ssh": "root@claw.test"}, executor=bad_ex)
    assert r2["ok"] is False and r2["drift"] is True
    st = [dict(x) for x in projections.state(conn) if x["id"] == "claw_today_plan"][0]
    assert st["drift"] == 1


async def test_verify_skips_when_no_source(conn):
    r = await projections.verify(conn, "claw_today_plan", executor=_Recorder())
    assert r["ok"] and r["skipped"] == "no_source" and r["drift"] is False


async def test_rebuild_restores_deleted_projection(conn):
    """验收：投影被删（远端读回空）后 rebuild 覆盖，内容与权威源逐字节一致。"""
    _seed_approved(conn, _today())
    want = projections.render_today_plan(conn)
    written = []

    class _World:
        """有状态 fake 远端：cat 读回已写入内容，写命令把负载解码存入。"""

        def __init__(self):
            self.rc = 0

        async def __call__(self, cmd):
            remote = cmd[-1]
            if remote.startswith("cat "):
                return _Proc(0, written[-1] if written else "")
            m = re.search(r"printf %s ([A-Za-z0-9+/=]+) ", remote)
            written.append(base64.b64decode(m.group(1)).decode("utf-8"))
            return _Proc(0, "")

    world = _World()
    # 远端为空 -> 漂移
    v = await projections.verify(conn, "claw_today_plan",
                                 opts={"claw_ssh": "root@claw.test"}, executor=world)
    assert v["drift"] is True and v["remote_bytes"] == 0
    # rebuild 覆盖
    rs = await projections.rebuild(conn, "claw_today_plan",
                                   opts={"claw_ssh": "root@claw.test"}, executor=world)
    assert rs[0]["ok"] and rs[0]["written"]
    assert written[-1] == want
    # 再校验一致
    v2 = await projections.verify(conn, "claw_today_plan",
                                  opts={"claw_ssh": "root@claw.test"}, executor=world)
    assert v2["ok"] and v2["drift"] is False


# ---------------------------------------------------------------- 巡检作业

class _Capture:
    def __init__(self):
        self.sent = []

    def __call__(self, opts, text, channels, runner=None):
        self.sent.append(text)
        return (["feishu"], [])


async def test_guard_rebuilds_drift_and_alerts(conn, monkeypatch):
    cap = _Capture()
    monkeypatch.setattr(alerting, "_dispatch", cap)
    _seed_approved(conn, _today())
    bad_remote = _Recorder(out_by_cat="旧内容", rc=0)
    monkeypatch.setattr(projections, "_default_exec", bad_remote)

    ctx = jobs.JobContext(conn=conn, opts={"claw_ssh": "root@claw.test"}, db_path="")
    r = await jobs.projection_guard(ctx)
    assert r["checked"] == 1
    assert r["findings"] == ["claw_today_plan:rebuilt"]
    assert len(cap.sent) == 1 and "投影漂移" in cap.sent[0] and "已自动重建" in cap.sent[0]
    st = [dict(x) for x in projections.state(conn) if x["id"] == "claw_today_plan"][0]
    assert st["last_ok"] == 1 and st["drift"] == 0
    assert len(bad_remote.calls) >= 2  # 一次 cat 校验 + 一次写


async def test_guard_silent_when_no_source(conn, monkeypatch):
    cap = _Capture()
    monkeypatch.setattr(alerting, "_dispatch", cap)
    ex = _Recorder()
    monkeypatch.setattr(projections, "_default_exec", ex)
    ctx = jobs.JobContext(conn=conn, opts={"claw_ssh": "root@claw.test"}, db_path="")
    r = await jobs.projection_guard(ctx)
    assert r == {"checked": 1, "findings": []}
    assert cap.sent == [] and ex.calls == []


async def test_guard_silent_when_consistent(conn, monkeypatch):
    cap = _Capture()
    monkeypatch.setattr(alerting, "_dispatch", cap)
    _seed_approved(conn, _today())
    want = projections.render_today_plan(conn)
    consistent = _Recorder(out=want)
    monkeypatch.setattr(projections, "_default_exec", consistent)
    ctx = jobs.JobContext(conn=conn, opts={"claw_ssh": "root@claw.test"}, db_path="")
    r = await jobs.projection_guard(ctx)
    assert r["findings"] == []
    assert cap.sent == []
    assert len(consistent.calls) == 1  # 只读校验，不写


async def test_guard_rebuild_failure_alerts_critical(conn, monkeypatch):
    cap = _Capture()
    monkeypatch.setattr(alerting, "_dispatch", cap)
    _seed_approved(conn, _today())
    broken = _Recorder(rc=255)  # cat 与写都失败
    monkeypatch.setattr(projections, "_default_exec", broken)
    ctx = jobs.JobContext(conn=conn, opts={"claw_ssh": "root@claw.test"}, db_path="")
    r = await jobs.projection_guard(ctx)
    assert r["findings"] == ["claw_today_plan:rebuild_failed"]
    assert len(cap.sent) == 1 and "重建失败" in cap.sent[0]
    rows = [dict(x) for x in conn.execute(
        "SELECT level, delivered FROM alert_log WHERE source='projection:claw_today_plan'")]
    assert rows and rows[0]["level"] == alerting.LEVEL_CRITICAL


# ---------------------------------------------------------------- 调度注册

def test_projection_guard_job_registered_before_briefing():
    spec = next((s for s in jobs.JOBS if s.id == "projection_guard"), None)
    assert spec is not None, " JOBS 缺少 projection_guard"
    assert spec.trigger == {"type": "cron", "hour": 6, "minute": 30}
    assert spec.stale_after_minutes == 1800
    assert spec.alert_severity == "critical"


def asyncio_run(coro):
    return asyncio.run(coro)


async def test_verify_with_explicit_plan_date(conn):
    """运维按日期校验：批准过的旧日期也能单独校验，不走今天/明天规则。"""
    _seed_approved(conn, "2026-12-11")
    want = projections.render_today_plan(conn, plan_date="2026-12-11")
    ex = _Recorder(out=want)
    r = await projections.verify(conn, "claw_today_plan", opts={"claw_ssh": "root@claw.test"},
                                 executor=ex, plan_date="2026-12-11")
    assert r["ok"] and r["drift"] is False
