import pytest

from hub.app import create_app


async def test_lifespan_starts_scheduler(tmp_path):
    """12-08 回归：自定义 lifespan 会顶掉 on_event("startup")，
    调度器曾经从未启动 → 收割/判分/计划/反思/周报全部静默不跑。"""
    app = create_app(db_path=str(tmp_path / "t.db"), internal_token="tok",
                     enable_mcp=True, statedb_path=str(tmp_path / "state.db"))
    async with app.router.lifespan_context(app):
        sched = getattr(app.state, "scheduler", None)
        assert sched is not None, "lifespan 内没有调度器"
        assert sched.running, "调度器没启动"
        ids = {j.id for j in sched.get_jobs()}
        assert {"harvest_hermes", "score_pending", "nightly_plan",
                "nightly_reflect", "weekly_reflect", "weekly_report"} <= ids


async def test_healthz_exposes_scheduler(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"), internal_token="tok")
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert "scheduler" in body
