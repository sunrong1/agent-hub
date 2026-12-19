"""12-17 A+B：反思提案打转 + 偏科治理。

A：注入近 3 期提案回执（文本/决策/note/距今天数），硬规则「上轮已提未落地的主题，
   本轮必须先写未落地根因，禁止原样重提」。
B：提案配额——系统自监控类 ≤1 条，人/北极星行为类 ≥1 条。

事故复盘：12-12~12-16 连续五篇反思头条都是 judge 积压，提案全是「加告警/加校验」，
无一篇追问「上轮提案为什么没落地」；19 条提案里 14 条是系统自监控。
"""
import json
from datetime import datetime, timedelta, timezone

from hub import reflector
from hub.adapters import AgentResult


def _seed_reflection(conn, period, proposals, created_at=None):
    conn.execute(
        "INSERT INTO reflections(period,findings_json,status,proposals_json,created_at) "
        "VALUES(?,?,'new',?,?)",
        (period, json.dumps({"note": "x"}, ensure_ascii=False),
         json.dumps(proposals, ensure_ascii=False),
         created_at or (datetime.now(timezone.utc) - timedelta(days=1)).strftime(
             "%Y-%m-%dT%H:%M:%SZ")))
    conn.commit()


def _capture_adapter(store, answer="## 做对了什么\nok"):
    class FakeAdapter:
        async def run(self, task, **kw):
            store["task"] = task
            return AgentResult(status="ok", answer=answer)
    return FakeAdapter()


async def _run(conn, store, answer="## 做对了什么\nok"):
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    return await reflector.run_reflection(conn, {}, adapter=_capture_adapter(store, answer),
                                          executor=fake_exec, push=fake_push)


def test_reflect_task_has_prior_proposals_rules():
    """A：提示词必须含上轮提案回执占位 + 未落地根因硬规则"""
    t = reflector.REFLECT_TASK
    assert "{prior_proposals}" in t, "必须注入上轮提案回执"
    assert "未落地根因" in t
    assert "禁止原样重提" in t


def test_reflect_task_has_proposal_quota():
    """B：提案配额——自监控 ≤1，人/北极星行为 ≥1"""
    t = reflector.REFLECT_TASK
    assert "配额" in t
    assert "自监控" in t and "≤1" in t
    assert "≥1" in t


async def test_prior_proposals_injected_with_decision_and_age(conn):
    """近 3 期提案的文本/状态/决策理由/距今天数都要进 prompt"""
    store = {}
    _seed_reflection(conn, "daily:2026-12-14", [
        {"id": "p1", "text": "给 judge 积压加告警", "status": "rejected",
         "decided_at": "2026-12-15T01:00:00Z", "decision_note": "告警太多会麻木，先减量"},
        {"id": "p2", "text": "worklog 缺失加留痕字段", "status": "pending",
         "decided_at": None, "decision_note": None},
    ])
    await _run(conn, store)
    task = store["task"]
    assert "给 judge 积压加告警" in task
    assert "rejected" in task
    assert "告警太多会麻木" in task, "决策理由必须回灌"
    assert "worklog 缺失加留痕字段" in task
    assert "pending" in task


async def test_prior_proposals_limited_to_recent_three(conn):
    """只回灌近 3 期，第 4 期及更早不进 prompt（防上下文膨胀）"""
    store = {}
    for i, d in enumerate(["2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13",
                           "2026-12-14", "2026-12-15"]):
        _seed_reflection(conn, f"daily:{d}", [
            {"id": "p1", "text": f"提案-{d}", "status": "pending",
             "decided_at": None, "decision_note": None}])
    await _run(conn, store)
    task = store["task"]
    assert "提案-2026-12-15" in task
    assert "提案-2026-12-13" in task
    assert "提案-2026-12-10" not in task, "第 4 期及更早不得注入"


async def test_prior_proposals_excludes_current_period(conn):
    """当期自身提案不得当作「上轮」回灌（重跑反思时尤其重要）"""
    store = {}
    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    _seed_reflection(conn, f"daily:{today}", [
        {"id": "p1", "text": "当期自己的提案", "status": "pending",
         "decided_at": None, "decision_note": None}])
    await _run(conn, store)
    assert "当期自己的提案" not in store["task"]


async def test_prior_proposals_empty_graceful(conn):
    """没有任何历史提案时不炸，给明确占位（不编造）"""
    store = {}
    r = await _run(conn, store)
    assert r["degraded"] is False
    assert "无历史提案" in store["task"] or "无上轮提案" in store["task"]


async def test_prior_proposals_text_truncated(conn):
    """护栏：超长提案文本必须截断，防止单条提案撑爆 prompt（12-15 console 提案 >1000 字）"""
    store = {}
    _seed_reflection(conn, "daily:2026-12-16", [
        {"id": "p1", "text": "长" * 2000, "status": "approved",
         "decided_at": "2026-12-16T01:00:00Z", "decision_note": "批准"},
    ])
    await _run(conn, store)
    task = store["task"]
    assert "长" * 2000 not in task, "不得注入完整超长文本"
    assert len(task) < 8000, "prompt 总长需受控"
