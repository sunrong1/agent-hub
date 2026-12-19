
import json

import httpx
from hub.app import create_app


def _app(tmp_path):
    return create_app(db_path=str(tmp_path / "t.db"), internal_token="tok",
                      console_token="ctok")


def _seed_props(app):
    conn = app.state.conn
    conn.execute(
        "INSERT INTO reflections(period, findings_json, proposals_json, status, created_at) "
        "VALUES(?,?,?,?,?)",
        ("daily:2026-12-16", json.dumps({"note": "n"}),
         json.dumps([
             {"id": "p1", "text": "提案一", "status": "pending",
              "decided_at": None, "decision_note": None},
             {"id": "p2", "text": "提案二", "status": "pending",
              "decided_at": None, "decision_note": None},
         ]), "new", "2026-12-16T14:31:00Z"))
    conn.commit()
    return conn


async def test_decide_requires_console_token(tmp_path):
    app = _app(tmp_path)
    _seed_props(app)
    body = {"period": "daily:2026-12-16", "id": "p1", "decision": "approved"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.post("/api/v1/proposals/decide", json=body)
        assert r.status_code == 401
        r = await c.post("/api/v1/proposals/decide", json=body,
                         headers={"Authorization": "Bearer tok"})
        assert r.status_code == 401


async def test_decide_approve_and_reject_persist(tmp_path):
    app = _app(tmp_path)
    conn = _seed_props(app)
    hdr = {"Authorization": "Bearer ctok"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.post("/api/v1/proposals/decide",
                         json={"period": "daily:2026-12-16", "id": "p1",
                               "decision": "approved", "note": "做"}, headers=hdr)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["status"] == "approved" and d["proposal_id"] == "p1"
        assert d["decided_at"]
        # 12-17 C：rejected 不带理由 → 409（门禁拦截，不得落库）
        r = await c.post("/api/v1/proposals/decide",
                         json={"period": "daily:2026-12-16", "id": "p2",
                               "decision": "rejected"}, headers=hdr)
        assert r.status_code == 409, r.text
        # 带足理由 → 200
        r = await c.post("/api/v1/proposals/decide",
                         json={"period": "daily:2026-12-16", "id": "p2",
                               "decision": "rejected",
                               "note": "与北极星三支柱无关，先搁置"}, headers=hdr)
        assert r.status_code == 200, r.text
    data = json.loads(conn.execute(
        "SELECT proposals_json FROM reflections WHERE period=?",
        ("daily:2026-12-16",)).fetchone()[0])
    by_id = {p["id"]: p for p in data}
    assert by_id["p1"]["status"] == "approved"
    assert by_id["p1"]["decision_note"] == "做"
    assert by_id["p2"]["status"] == "rejected"


async def test_decide_validates_input(tmp_path):
    app = _app(tmp_path)
    _seed_props(app)
    hdr = {"Authorization": "Bearer ctok"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.post("/api/v1/proposals/decide",
                         json={"period": "daily:2026-12-16", "id": "p1",
                               "decision": "maybe"}, headers=hdr)
        assert r.status_code == 422
        r = await c.post("/api/v1/proposals/decide",
                         json={"period": "daily:2026-12-16", "id": "p9",
                               "decision": "approved"}, headers=hdr)
        assert r.status_code == 404
        r = await c.post("/api/v1/proposals/decide",
                         json={"period": "daily:1999-01-01", "id": "p1",
                               "decision": "approved"}, headers=hdr)
        assert r.status_code == 404


async def test_decide_api_supports_lifecycle_progress(tmp_path):
    """控制台 API 支持 approved→implemented→verified 推进；跳步 409。"""
    app = _app(tmp_path)
    _seed_props(app)
    hdr = {"Authorization": "Bearer ctok"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.post("/api/v1/proposals/decide",
                         json={"period": "daily:2026-12-16", "id": "p1",
                               "decision": "implemented"}, headers=hdr)
        assert r.status_code == 409
        r = await c.post("/api/v1/proposals/decide",
                         json={"period": "daily:2026-12-16", "id": "p1",
                               "decision": "approved"}, headers=hdr)
        assert r.status_code == 200
        r = await c.post("/api/v1/proposals/decide",
                         json={"period": "daily:2026-12-16", "id": "p1",
                               "decision": "implemented"}, headers=hdr)
        assert r.status_code == 200 and r.json()["status"] == "implemented"
        r = await c.post("/api/v1/proposals/decide",
                         json={"period": "daily:2026-12-16", "id": "p1",
                               "decision": "verified"}, headers=hdr)
        assert r.status_code == 200 and r.json()["status"] == "verified"
