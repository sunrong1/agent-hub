"""P2-4 MCP 面：proposal_list / proposal_decide 端到端。"""
import json
import pytest
from hub import reflector, mcp_face
from hub.adapters import AgentResult

NOTE = "## 改进提案\n1. 补数字口径规则\n2. nightly 超时改 900s"


@pytest.fixture
async def mcp_with_proposal(conn):
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer=NOTE)
    async def fake_exec(cmd): return 0, "", ""
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, period="daily:2026-12-11")
    return mcp_face.build_mcp(conn, {})


async def test_mcp_list_and_decide_proposal(conn, mcp_with_proposal):
    mcp = mcp_with_proposal
    tools = {t.name for t in await mcp.list_tools()}
    assert "proposal_list" in tools and "proposal_decide" in tools

    r = await mcp.call_tool("proposal_list", {"period": "daily:2026-12-11"})
    data = json.loads(r.content[0].text)
    assert data["by_status"]["pending"] == 2

    r = await mcp.call_tool("proposal_decide", {
        "period": "daily:2026-12-11", "proposal_id": "p1",
        "decision": "approved", "note": "周评审通过"})
    data = json.loads(r.content[0].text)
    assert data["ok"] is True and data["status"] == "approved"

    r = await mcp.call_tool("proposal_list", {"period": "daily:2026-12-11", "status": "pending"})
    data = json.loads(r.content[0].text)
    assert len(data["proposals"]) == 1
