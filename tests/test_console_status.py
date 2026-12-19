import json

import httpx
from hub.app import create_app


def _app(tmp_path, **kw):
    return create_app(db_path=str(tmp_path / "t.db"), internal_token="tok",
                      console_token="ctok", **kw)


async def test_status_requires_console_token(tmp_path):
    app = _app(tmp_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/api/v1/status")
        assert r.status_code == 401
        r = await c.get("/api/v1/status",
                        headers={"Authorization": "Bearer tok"})  # internal_token 不是 console token
        assert r.status_code == 401
        r = await c.get("/api/v1/status",
                        headers={"Authorization": "Bearer wrong"})
        assert r.status_code == 401


async def test_status_shape_and_readonly(tmp_path):
    app = _app(tmp_path)
    conn = app.state.conn
    conn.execute(
        "INSERT INTO agent_health(agent, checked_at, alive, detail, fail_streak) "
        "VALUES(?,?,?,?,?)",
        ("claw", "2026-12-15T14:46:34Z", 1,
         json.dumps({"jobs": 6, "enabled": 5,
                     "reflects": [{"name": "每日7点反思与计划",
                                   "next_run_at": "2026-12-16T07:00:00+08:00",
                                   "last_status": "ok"}]}), 0))
    conn.execute(
        "INSERT INTO scheduler_job_state(job_id, last_success_at, last_failure_at, "
        "last_error, consecutive_failures, missed_runs, missed_total, total_runs, "
        "total_failures, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("watchdog", "2026-12-15T14:46:34Z", None, None, 0, 0, 0, 119, 0,
         "2026-12-15T14:46:34Z"))
    conn.execute(
        "INSERT INTO reflections(period, findings_json, proposals_json, status, created_at) "
        "VALUES(?,?,?,?,?)",
        ("daily:2026-12-15", json.dumps({"note": "测试反思笔记"}),
         json.dumps([{"id": "p1", "text": "测试提案A", "status": "pending",
                      "decided_at": None, "decision_note": None}]),
         "new", "2026-12-15T14:31:45.664Z"))
    conn.commit()
    before = conn.execute("SELECT COUNT(*) FROM agent_health").fetchone()[0]

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/api/v1/status", headers={"Authorization": "Bearer ctok"})

    assert r.status_code == 200
    d = r.json()
    for k in ["generated_at", "overview", "agents", "jobs", "infrastructure",
              "eval", "reflections", "entropy", "cost", "timeline"]:
        assert k in d, k
    assert d["overview"]["status"] in ("healthy", "degraded", "unknown")
    assert any(a["name"] == "hermes-claw" for a in d["agents"])
    claw = [a for a in d["agents"] if a["name"] == "hermes-claw"][0]
    assert claw["alive"] is True and claw["hermes"]["jobs"] == 6
    assert any(j["job_id"] == "watchdog" for j in d["jobs"]["states"])
    assert d["reflections"]["pending"] >= 1
    assert d["reflections"]["all"][0]["id"] == "p1"
    # 只读无副作用
    after = conn.execute("SELECT COUNT(*) FROM agent_health").fetchone()[0]
    assert before == after


async def test_console_static_served(tmp_path):
    site = tmp_path / "dist"
    site.mkdir()
    (site / "index.html").write_text("<html>PAOS CONSOLE</html>", encoding="utf-8")
    app = _app(tmp_path, console_dir=str(site))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/console/")
        assert r.status_code == 200 and "PAOS CONSOLE" in r.text

async def test_cost_status_normalizes_null_to_unknown(tmp_path):
    """成本卡片口径：历史 NULL 与 unknown 归并，不再出现裸 "null" 键。"""
    app = _app(tmp_path)
    conn = app.state.conn
    conn.execute(
        "INSERT INTO model_calls(source,provider,model,cost_status,prompt_tokens,completion_tokens) "
        "VALUES('s','minimax-cn','m',NULL,10,5)")
    conn.execute(
        "INSERT INTO model_calls(source,provider,model,cost_status,prompt_tokens,completion_tokens) "
        "VALUES('s','minimax-cn','m','unknown',10,5)")
    conn.commit()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/api/v1/status", headers={"Authorization": "Bearer ctok"})
    assert r.status_code == 200
    cost = r.json()["cost"]
    assert "null" not in cost["cost_status"]
    assert cost["cost_status"] == {"unknown": 2}
    assert cost["cost_unknown_calls"] == 2


async def test_reflections_lifecycle_metrics(tmp_path):
    """提案生命周期计数与转化率：pending/approved/implemented/verified/rejected。"""
    app = _app(tmp_path)
    conn = app.state.conn
    props = [
        {"id": "p1", "text": "t1", "status": "pending", "decided_at": None, "decision_note": None},
        {"id": "p2", "text": "t2", "status": "approved", "decided_at": "2026-12-17T00:00:00Z", "decision_note": None},
        {"id": "p3", "text": "t3", "status": "implemented", "decided_at": "2026-12-17T00:01:00Z", "decision_note": None},
        {"id": "p4", "text": "t4", "status": "verified", "decided_at": "2026-12-17T00:02:00Z", "decision_note": None},
        {"id": "p5", "text": "t5", "status": "rejected", "decided_at": "2026-12-17T00:03:00Z", "decision_note": None},
    ]
    conn.execute(
        "INSERT INTO reflections(period, findings_json, proposals_json, status, created_at) "
        "VALUES(?,?,?,?,?)",
        ("daily:2026-12-17", json.dumps({"note": "n"}), json.dumps(props),
         "new", "2026-12-17T00:00:00Z"))
    conn.commit()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/api/v1/status", headers={"Authorization": "Bearer ctok"})
    ref = r.json()["reflections"]
    assert ref["pending"] == 1 and ref["approved"] == 1 and ref["rejected"] == 1
    assert ref["implemented"] == 1 and ref["verified"] == 1
    m = ref["metrics"]
    assert m["total"] == 5
    assert m["approved_total"] == 3   # approved + implemented + verified
    assert m["implemented_total"] == 2
    assert m["verified_total"] == 1
    assert m["implement_rate"] == round(2 / 3, 3)
