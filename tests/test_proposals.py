"""P2-4 反思提案闭环：结构化抽取 + 批准/否决台账。TDD 红灯先行。"""
import json
import pytest
from hub import proposals, reflector
from hub.adapters import AgentResult

SAMPLE_NOTE = """## 做对了什么
1. 评测矩阵上线

## 做错了什么
1. 门禁漏拦（根因：规则未覆盖）

## 改进提案(≤3条,可执行可验证)
1. 给 verifier 补数字口径规则
2. nightly 超时改 900s
3. 周报加 judge 一致率
"""


def test_extract_proposals_from_markdown():
    ps = proposals.extract_proposals(SAMPLE_NOTE)
    assert len(ps) == 3
    assert all(p["status"] == "pending" for p in ps)
    assert "verifier" in ps[0]["text"]
    assert [p["id"] for p in ps] == ["p1", "p2", "p3"]


def test_extract_proposals_no_section_returns_empty():
    assert proposals.extract_proposals("只有正文，没有提案章节") == []


def test_extract_proposals_caps_at_three():
    note = "## 改进提案\n" + "\n".join(f"{i}. 提案{i}" for i in range(1, 6))
    assert len(proposals.extract_proposals(note)) == 3


async def test_reflector_persists_proposals(conn):
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer=SAMPLE_NOTE)
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    row = conn.execute("SELECT proposals_json FROM reflections").fetchone()
    data = json.loads(row["proposals_json"])
    assert len(data) == 3 and data[0]["status"] == "pending"


async def test_reflector_degraded_has_empty_proposals(conn):
    """降级不应凭空造提案，但要留痕，不能是 None。"""
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="timeout")
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    row = conn.execute("SELECT proposals_json FROM reflections").fetchone()
    data = json.loads(row["proposals_json"])
    assert data == []


async def test_rerun_preserves_decided_proposals(conn):
    """防呆：周环已批准的提案，不能被下一次同 period 反思重跑冲掉。"""
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer=SAMPLE_NOTE)
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push, period="daily:2026-12-10")
    proposals.decide_proposal(conn, "daily:2026-12-10", "p1", "approved", note="周评审通过")
    # 重跑同 period
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push, period="daily:2026-12-10")
    data = json.loads(conn.execute(
        "SELECT proposals_json FROM reflections WHERE period='daily:2026-12-10'").fetchone()[0])
    assert data[0]["status"] == "approved"
    assert data[0]["decision_note"] == "周评审通过"
    assert data[1]["status"] == "pending"


async def test_list_and_decide_proposals(conn):
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer=SAMPLE_NOTE)
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push, period="daily:2026-12-10")
    pending = proposals.list_proposals(conn, period="daily:2026-12-10", status="pending")
    assert len(pending["proposals"]) == 3
    # 12-17 C：rejected 理由须 ≥10 字（"成本过高" 4 字会被门禁拦截）
    r = proposals.decide_proposal(conn, "daily:2026-12-10", "p2", "rejected",
                                  note="成本过高，先做兜底再谈优化")
    assert r["status"] == "rejected"
    assert r["decided_at"]  # 台账时间戳
    pending2 = proposals.list_proposals(conn, status="pending")
    assert len(pending2["proposals"]) == 2
    allp = proposals.list_proposals(conn, period="daily:2026-12-10")
    assert allp["by_status"]["rejected"] == 1


def test_decide_rejects_invalid(conn):
    with pytest.raises(ValueError):
        proposals.decide_proposal(conn, "nope", "p1", "approved")


def test_mark_progress_lifecycle_and_guards(conn):
    """批准→实施→验证 生命周期推进 + 状态守卫（不能跳步/乱序）。"""
    conn.execute(
        "INSERT INTO reflections(period, findings_json, proposals_json, status, created_at) "
        "VALUES(?,?,?,?,?)",
        ("daily:2026-12-17", "{}",
         json.dumps([{"id": "p1", "text": "t", "status": "pending",
                      "decided_at": None, "decision_note": None}]),
         "new", "2026-12-17T00:00:00Z"))
    conn.commit()
    with pytest.raises(ValueError):
        proposals.mark_progress(conn, "daily:2026-12-17", "p1", "implemented")  # 未批准不能实施
    proposals.decide_proposal(conn, "daily:2026-12-17", "p1", "approved")
    with pytest.raises(ValueError):
        proposals.mark_progress(conn, "daily:2026-12-17", "p1", "verified")  # 未实施不能验证
    r = proposals.mark_progress(conn, "daily:2026-12-17", "p1", "implemented", note="已上线")
    assert r["status"] == "implemented" and r["decided_at"]
    with pytest.raises(ValueError):
        proposals.mark_progress(conn, "daily:2026-12-17", "p1", "approved")  # 非推进状态
    r2 = proposals.mark_progress(conn, "daily:2026-12-17", "p1", "verified", note="验证通过")
    assert r2["status"] == "verified"
    row = conn.execute(
        "SELECT proposals_json FROM reflections WHERE period='daily:2026-12-17'").fetchone()
    assert json.loads(row[0])[0]["status"] == "verified"
