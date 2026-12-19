"""12-09 回归：nightly 作业超时 + 计划定稿发布。

根因D（作业超时）：service.py 的 _tracked 用统一 timeout=300s 包住作业，
    而 nightly adapter 自身要 900s（12-18 收到 540s）→ 外层护栏永远先杀，
    nightly_plan 必然报 'timeout after 300s'（12-08 21:30 实测，last_success=None）。
根因E（定稿缺失）：plan_approve 只有 MCP 工具、没有任何自动调用者
    → 计划永远停在 status=draft，claw 的 today-plan.txt 自 12-07 11:09 起就没更新过。
"""
import asyncio
import json

import pytest

from hub import plans
from hub.service import NIGHTLY_TIMEOUT, build_scheduler


FIXED = [{"name": "锻炼", "start": "07:00", "end": "07:40"},
         {"name": "亲子实验", "start": "19:30", "end": "20:30"}]


def _seed(conn, plan_date="2026-12-09", status="draft"):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks',?)",
                 (json.dumps(FIXED, ensure_ascii=False),))
    draft = {"fixed_blocks": FIXED,
             "tasks": [{"start": "18:30", "end": "19:00", "title": "投递 博西 BSH"}],
             "carry_over": []}
    conn.execute("DELETE FROM plans WHERE plan_date=?", (plan_date,))
    conn.execute("INSERT INTO plans(plan_date,draft_json,generated_by,agent_id,status) "
                 "VALUES(?,?,?,?,?)",
                 (plan_date, json.dumps(draft, ensure_ascii=False), "hermes", "dev", status))
    conn.commit()


# ---------- 根因D：作业级超时 ----------

def test_nightly_timeout_exceeds_adapter_timeout():
    """外层作业超时必须 > nightly adapter 自身的 540s（12-18 收口）。"""
    assert NIGHTLY_TIMEOUT > 540, \
        f"NIGHTLY_TIMEOUT={NIGHTLY_TIMEOUT} 不大于 adapter 的 540s → 外层先杀"


def test_nightly_plan_job_uses_long_timeout():
    """_tracked 支持单作业超时覆盖；nightly_plan 必须在注册表里声明长超时。

    2026-12-14 L3 重构：作业声明迁到 jobs.JobSpec，原「拆 service 源码找
    job_timeout=NIGHTLY_TIMEOUT」的写法必然失配。改为直接读注册表里的真实值——
    它验证的是装配后作业实际拿到的预算，比看源码文本更接近运行时事实。
    """
    from hub import jobs
    spec = next((s for s in jobs.JOBS if s.id == "nightly_plan"), None)
    assert spec is not None, "注册表里没有 nightly_plan"
    assert spec.timeout == jobs.NIGHTLY_TIMEOUT, \
        "nightly_plan 超时=%r，不是 NIGHTLY_TIMEOUT(%r) → 仍会被 300s 外层护栏杀掉" % (
            spec.timeout, jobs.NIGHTLY_TIMEOUT)
    assert spec.timeout > 540


async def test_tracked_accepts_job_timeout_override(conn, monkeypatch):
    """_tracked 必须按 JobSpec.timeout 设外层预算，而不是全局 300s。

    12-08 实测根因D：nightly adapter 自身要 900s（现 540s），外层护栏 300s 永远先杀
    → nightly_plan 必然报 'timeout after 300s'，计划永远不落库。

    2026-12-14：原断言用 inspect.getsource 在 service.py 里搜
    "def _tracked(job_id, factory, job_timeout=None)" 字符串——L5 把 _tracked
    改成接收 JobSpec（告警口径需要 severity）后自然失配。改为**真跑一个慢作业**
    看台账里的超时秒数，测的是行为不是长相。
    """
    import asyncio

    from hub import alerting, jobs, service

    async def _slow(ctx):
        await asyncio.sleep(3)

    spec = jobs.JobSpec("t_slow", {"type": "interval", "minutes": 15}, _slow,
                        timeout=1)
    monkeypatch.setattr(jobs, "JOBS", (spec,))
    # 不真发飞书/SSH：本用例只关心超时预算
    monkeypatch.setattr(alerting, "_dispatch", lambda *a, **k: ([], []))

    s = service.build_scheduler(conn, "/nonexistent", {})
    await s.get_job("t_slow").func()

    row = conn.execute("SELECT last_error FROM scheduler_job_state "
                       "WHERE job_id='t_slow'").fetchone()
    assert row is not None, "作业没落台账"
    assert "timeout after 1s" in (row["last_error"] or ""), (
        "外层预算没用 JobSpec.timeout，实际记录: %r" % (row["last_error"],))


def test_nightly_plan_catchup_also_uses_long_timeout():
    """补跑作业同样要长超时（它也会 spawn 一次 nightly generate）。

    2026-12-14：同 test_nightly_plan_job_uses_long_timeout，改为读注册表真值。
    """
    from hub import jobs
    spec = next((s for s in jobs.JOBS if s.id == "nightly_plan_catchup"), None)
    assert spec is not None, "注册表里没有 nightly_plan_catchup"
    assert spec.timeout == jobs.NIGHTLY_TIMEOUT, \
        "nightly_plan_catchup 超时=%r，不是 NIGHTLY_TIMEOUT" % (spec.timeout,)


# ---------- 根因E：定稿发布 ----------

def test_publish_job_exists_and_scheduled_at_2215():
    """夜间阶梯：22:00 生成计划 -> 22:15 定稿发布（落在阿里云 4 折窗口内）。"""
    s = build_scheduler(None, "/tmp/x", {"nightly_catchup": False})
    job = s.get_job("nightly_plan_publish")
    assert job is not None, "缺少定稿发布作业：计划永远停在 draft"
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert fields.get("hour") == "22"
    assert fields.get("minute") == "15"


def test_approve_and_push_marks_approved(conn):
    """定稿：status 从 draft 变 approved，pushed 字段存在。"""
    _seed(conn)
    r = asyncio.run(plans.approve_and_push(conn, "2026-12-09", "127.0.0.1:1"))
    assert r["status"] == "approved"
    assert "pushed" in r
    row = conn.execute("SELECT status FROM plans WHERE plan_date='2026-12-09'").fetchone()
    assert row["status"] == "approved"


def test_approve_and_push_is_idempotent(conn):
    _seed(conn)
    asyncio.run(plans.approve_and_push(conn, "2026-12-09", "127.0.0.1:1"))
    r2 = asyncio.run(plans.approve_and_push(conn, "2026-12-09", "127.0.0.1:1"))
    assert r2["status"] == "already_approved"


def test_approve_and_push_missing_plan_raises(conn):
    with pytest.raises(ValueError):
        asyncio.run(plans.approve_and_push(conn, "1999-01-01", "127.0.0.1:1"))
