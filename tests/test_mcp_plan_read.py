"""读面（2026-12-11）：plan_get / plan_template —— 终结 fixed_blocks「原样一致」无课可抄。"""
import json

from hub import identity, mcp_face


FB = [{"name": "锻炼(周日)", "start": "07:30", "end": "08:00"},
      {"name": "亲子实验(周六/周日)", "start": "19:30", "end": "20:30"}]


def _seed(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks',?)",
                 (json.dumps(FB, ensure_ascii=False),))
    conn.commit()
    identity.set_current_agent("dev")


def _data(r):
    return json.loads(r.content[0].text)


async def test_plan_template_returns_verbatim(conn):
    _seed(conn)
    mcp = mcp_face.build_mcp(conn, {})
    d = _data(await mcp.call_tool("plan_template", {}))
    assert d["fixed_blocks"] == FB
    assert d["rules"]["no_task_after"] == "22:30"


async def test_plan_save_then_get_roundtrip(conn):
    _seed(conn)
    mcp = mcp_face.build_mcp(conn, {})
    draft = {"fixed_blocks": FB, "tasks": [{"start": "19:35", "title": "投励德"}]}
    r = _data(await mcp.call_tool("plan_save", {
        "plan_date": "2099-01-02", "draft_json": json.dumps(draft, ensure_ascii=False)}))
    assert r["status"] == "draft"
    g = _data(await mcp.call_tool("plan_get", {"plan_date": "2099-01-02"}))
    assert g["plans"][0]["draft"]["tasks"][0]["title"] == "投励德"
    recent = _data(await mcp.call_tool("plan_get", {}))
    assert any(p["plan_date"] == "2099-01-02" for p in recent["plans"])


async def test_plan_get_missing_date_returns_empty(conn):
    _seed(conn)
    mcp = mcp_face.build_mcp(conn, {})
    g = _data(await mcp.call_tool("plan_get", {"plan_date": "2099-12-31"}))
    assert g["plans"] == []


async def test_plan_read_denied_unknown_enforce(conn, monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    _seed(conn)
    identity.set_current_agent(None)
    mcp = mcp_face.build_mcp(conn, {})
    r = _data(await mcp.call_tool("plan_get", {}))
    t = _data(await mcp.call_tool("plan_template", {}))
    identity.set_current_agent("dev")
    assert r["ok"] is False and "unauthorized" in r["error"]
    assert t["ok"] is False and "unauthorized" in t["error"]
