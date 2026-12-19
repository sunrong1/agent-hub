"""P0 安全修复：MCP 写/敏感读工具过身份门禁（plan_approve / cost_query / proposal_decide）。

红线：任何会改变系统状态（批准计划、决策提案）或泄露成本账本的 MCP 工具，
在 enforce 模式下不得接受不可识别身份的调用。
"""
import json

import pytest

from hub import identity, mcp_face, plans


@pytest.fixture
def mcp(conn):
    return mcp_face.build_mcp(conn, {})


def _data(r):
    return json.loads(r.content[0].text)


async def test_plan_approve_denied_unknown_enforce(mcp, monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    identity.set_current_agent(None)
    r = await mcp.call_tool("plan_approve", {"plan_date": "2099-01-01"})
    data = _data(r)
    assert data["ok"] is False
    assert "unauthorized" in data["error"]


async def test_plan_approve_allowed_known_enforce(mcp, conn, monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    identity.set_current_agent("dev")
    plans.save_plan(conn, "2099-01-01", {"fixed_blocks": [], "tasks": []},
                    generated_by="test", agent_id="dev")
    r = await mcp.call_tool("plan_approve", {"plan_date": "2099-01-01"})
    data = _data(r)
    assert "unauthorized" not in str(data.get("error", ""))


async def test_plan_approve_observe_still_allows_unknown(mcp, monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "observe")
    identity.set_current_agent(None)
    r = await mcp.call_tool("plan_approve", {"plan_date": "2099-01-01"})
    data = _data(r)
    assert "unauthorized" not in str(data.get("error", ""))


async def test_cost_query_denied_unknown_enforce(mcp, monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    identity.set_current_agent(None)
    r = await mcp.call_tool("cost_query", {})
    data = _data(r)
    assert data["ok"] is False
    assert "unauthorized" in data["error"]


async def test_cost_query_allowed_known_enforce(mcp, monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    identity.set_current_agent("claw")
    r = await mcp.call_tool("cost_query", {})
    data = _data(r)
    assert "by_provider" in data and "by_agent" in data


async def test_proposal_decide_denied_unknown_enforce(conn, mcp, monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    identity.set_current_agent(None)
    r = await mcp.call_tool("proposal_decide", {
        "period": "daily:2099-01-01", "proposal_id": "p1", "decision": "approved"})
    data = _data(r)
    assert data["ok"] is False
    assert "unauthorized" in data["error"]


async def test_proposal_decide_allowed_known_enforce(conn, mcp, monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    identity.set_current_agent("dev")
    r = await mcp.call_tool("proposal_decide", {
        "period": "daily:2099-01-01", "proposal_id": "p1", "decision": "approved"})
    data = _data(r)
    # 门禁放行后走到台账逻辑，报"reflection not found"而非 unauthorized
    assert "unauthorized" not in str(data.get("error", ""))


def test_gate_read_enforce_blocks_unknown(monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    err = identity.gate_read("unknown")
    assert err is not None and err["ok"] is False


def test_gate_read_enforce_allows_known(monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    assert identity.gate_read("dev") is None


def test_gate_read_observe_allows_unknown(monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "observe")
    assert identity.gate_read("unknown") is None


def test_current_agent_reset_restores_unknown():
    identity.set_current_agent(None)
    tok = identity.set_current_agent("dev")
    identity.reset_current_agent(tok)
    assert identity.current_agent() == "unknown"
