"""E2 精简版：entropy_trend 按周切片（不建表） + entropy_report 只读 MCP（过读门禁）。"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from hub import entropy, proposals
from hub import mcp_face
from hub import identity


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _seed_week(conn, days_ago, note_items):
    """在 days_ago 天前创建一期反思并写入提案，返回提案数。"""
    now = datetime.now(timezone.utc)
    period = "daily:seed-%d" % days_ago
    conn.execute(
        "INSERT INTO reflections(period,findings_json,status,proposals_json,created_at) "
        "VALUES(?, '{}','new','[]',?)", (period, _iso(now - timedelta(days=days_ago))))
    note = "## 改进提案\n" + "\n".join("%d. %s" % (i + 1, t)
                                       for i, t in enumerate(note_items))
    proposals.write_proposals(conn, period, note)


def test_entropy_trend_empty(conn):
    trend = entropy.entropy_trend(conn, weeks=4)
    assert len(trend) == 4
    assert all(row["entropy_new"] == 0 and row["e_net"] == 0 for row in trend)


def test_entropy_trend_weeks(conn):
    # 上周：新增2条、其中1条已解决 → 该周 e_net=+1
    _seed_week(conn, 8, ["上周甲", "上周乙"])
    last_period = "daily:seed-8"
    proposals.decide_proposal(conn, last_period, "p1", "approved")
    # 本周：新增1条未解决 → e_net=+1
    _seed_week(conn, 0, ["本周丙"])
    trend = entropy.entropy_trend(conn, weeks=4)
    by_week = {row["week"]: row for row in trend}
    assert len(trend) == 4
    # 新增按所属反思 created_at 归属周；解决按 decided_at 归属周（都是今天决定）
    total_new = sum(r["entropy_new"] for r in trend)
    total_resolved = sum(r["entropy_resolved"] for r in trend)
    assert total_new == 3 and total_resolved == 1
    # 本周应含今天的 decided_at 记录
    this_week = trend[-1]
    assert this_week["entropy_resolved"] == 1
    # e_net 口径：各周 new − resolved
    for row in trend:
        assert row["e_net"] == row["entropy_new"] - row["entropy_resolved"]


def test_entropy_trend_ignores_out_of_window(conn):
    _seed_week(conn, 40, ["很久以前的提案"])
    trend = entropy.entropy_trend(conn, weeks=4)
    assert all(row["entropy_new"] == 0 for row in trend)


@pytest.fixture
def mcp(conn):
    return mcp_face.build_mcp(conn, {})


def _data(r):
    return json.loads(r.content[0].text)


async def test_entropy_report_denied_unknown_enforce(mcp, monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    identity.set_current_agent(None)
    r = await mcp.call_tool("entropy_report", {})
    data = _data(r)
    assert data["ok"] is False and "unauthorized" in data["error"]


async def test_entropy_report_allowed_known_enforce(conn, mcp, monkeypatch):
    _seed_week(conn, 0, ["本周提案"])
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    identity.set_current_agent("dev")
    r = await mcp.call_tool("entropy_report", {"days": 7, "weeks": 4})
    data = _data(r)
    assert "current" in data and "trend" in data
    assert len(data["trend"]) == 4
    assert data["current"]["proposals"]["pending"] == 1
    assert "unauthorized" not in json.dumps(data)


async def test_entropy_report_observe_allows_unknown(mcp, monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "observe")
    identity.set_current_agent(None)
    r = await mcp.call_tool("entropy_report", {})
    data = _data(r)
    assert "current" in data and "trend" in data
