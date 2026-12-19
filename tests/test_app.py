import httpx
from hub.app import create_app

async def test_healthz(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"), internal_token="tok")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/healthz")
    assert r.status_code == 200 and r.json()["ok"] is True

async def test_eval_run_requires_token(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"), internal_token="tok")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/v1/eval/run", json={"case_ids": [1]})
    assert r.status_code == 401
