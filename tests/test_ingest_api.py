import httpx
from hub.app import create_app

ITEM = {"source": "arxiv", "url": "http://x/1", "title": "T",
        "fetched_at": "2026-12-06T00:00:00Z"}

async def test_ingest_auth_and_idempotent(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"), internal_token="tok")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r0 = await c.post("/api/v1/ingest", json=ITEM)
        assert r0.status_code == 401
        h = {"Authorization": "Bearer tok"}
        r1 = await c.post("/api/v1/ingest", json=ITEM, headers=h)
        assert r1.status_code == 200 and r1.json()["ok"] and not r1.json()["duplicated"]
        r2 = await c.post("/api/v1/ingest", json=ITEM, headers=h)
        assert r2.json()["duplicated"] is True
