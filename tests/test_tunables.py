"""P1 受控自改进（可调策略参数）测试：白名单 / 预算 / shadow 回放 / 回滚 / 自动回滚 / API。"""
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from hub import cost_guard, tunables
from hub.app import create_app

NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ins_call(conn, ts, cr=1000, seq=0):
    s = _iso(ts)
    conn.execute(
        "INSERT INTO model_calls(source, source_ref, agent, provider, model, "
        "prompt_tokens, completion_tokens, called_at, harvested_at, cache_read_tokens) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("test", "ref-%d-%s-%s" % (seq, s, cr), "hermes_dev", "minimax-cn",
         "MiniMax-M3.1-Flash", 100, 50, s, s, cr))


def test_catalog_defaults_and_kv_override(conn):
    assert tunables.get(conn, "cost_guard.max_rows") == 8
    conn.execute(
        "INSERT OR REPLACE INTO kv_config(key,value) "
        "VALUES('tunable:cost_guard.max_rows','4')")
    conn.commit()
    assert tunables.get(conn, "cost_guard.max_rows") == 4


def test_get_invalid_kv_falls_back(conn):
    conn.execute(
        "INSERT OR REPLACE INTO kv_config(key,value) "
        "VALUES('tunable:cost_guard.max_rows','999')")
    conn.commit()
    assert tunables.get(conn, "cost_guard.max_rows") == 8
    assert tunables.get(conn, "cost_guard.max_rows", 5) == 5
    conn.execute("UPDATE kv_config SET value='abc' WHERE key='tunable:cost_guard.max_rows'")
    conn.commit()
    assert tunables.get(conn, "cost_guard.max_rows") == 8


def test_propose_validation(conn):
    with pytest.raises(ValueError):
        tunables.propose(conn, "no.such", 1, "x")
    with pytest.raises(ValueError):
        tunables.propose(conn, "cost_guard.max_rows", 0, "x")        # 低于下限
    with pytest.raises(ValueError):
        tunables.propose(conn, "cost_guard.max_rows", 101, "x")      # 高于上限
    with pytest.raises(ValueError):
        tunables.propose(conn, "cost_guard.max_rows", 8, "x")        # no-op
    with pytest.raises(ValueError):
        tunables.propose(conn, "cost_guard.max_rows", 4, "   ")      # 缺理由


def test_propose_shadow_replay_and_baseline(conn):
    base = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    seq = 0
    for b in range(3):
        for i in range(5):
            _ins_call(conn, base + timedelta(minutes=15 * b, seconds=i), seq=seq)
            seq += 1
    conn.commit()
    ch = tunables.propose(conn, "cost_guard.max_rows", 4, "收紧 flood 阈值", now=NOW)
    assert ch["status"] == "proposed"
    sh = ch["shadow"]
    assert sh["replayable"] is True, sh
    assert sh["buckets"] == 3
    assert sh["old_breaches"] == 0 and sh["new_breaches"] == 3
    assert ch["baseline"]["e_net"] == 0


def test_approve_applies_kv_and_cost_guard_uses_it(conn):
    ch = tunables.propose(conn, "cost_guard.max_rows", 2, "压测阈值", now=NOW)
    out = tunables.approve(conn, ch["id"], actor="user", now=NOW)
    assert out["status"] == "active" and out["applied_at"]
    assert tunables.get(conn, "cost_guard.max_rows") == 2
    # 3 行 > 新阈值 2 → alert（默认 8 不会触发）
    for i in range(3):
        _ins_call(conn, datetime.now(timezone.utc), seq=i)
    conn.commit()
    r = cost_guard.check(conn, {})
    assert r["status"] == "alert", r
    assert any("行" in b for b in r["breaches"])


def test_rollback_restores_old_value(conn):
    ch = tunables.propose(conn, "cost_guard.max_rows", 4, "r", now=NOW)
    tunables.approve(conn, ch["id"], now=NOW)
    out = tunables.rollback(conn, ch["id"], actor="user",
                            reason="线上报错变多", now=NOW)
    assert out["status"] == "rolled_back"
    assert tunables.get(conn, "cost_guard.max_rows") == 8
    assert out["rollback_reason"] == "线上报错变多"


def test_weekly_budget_blocks_fourth_change(conn):
    for i, val in enumerate((7, 6, 5)):
        ch = tunables.propose(conn, "cost_guard.max_rows", val, "第%d次" % (i + 1), now=NOW)
        tunables.approve(conn, ch["id"], now=NOW)
    with pytest.raises(ValueError, match="预算"):
        tunables.propose(conn, "cost_guard.max_rows", 4, "第4次", now=NOW)


def test_duplicate_pending_blocked_and_reject_requires_reason(conn):
    ch = tunables.propose(conn, "cost_guard.max_rows", 4, "r", now=NOW)
    with pytest.raises(ValueError, match="待审批"):
        tunables.propose(conn, "cost_guard.max_rows", 5, "r2", now=NOW)
    with pytest.raises(ValueError):
        tunables.reject(conn, ch["id"], reason="")
    out = tunables.reject(conn, ch["id"], reason="重复", now=NOW)
    assert out["status"] == "rejected"
    ch2 = tunables.propose(conn, "cost_guard.max_rows", 5, "r2", now=NOW)
    assert ch2["status"] == "proposed"


def test_invalid_transitions(conn):
    with pytest.raises(ValueError, match="not found"):
        tunables.approve(conn, 999)
    ch = tunables.propose(conn, "cost_guard.max_rows", 4, "r", now=NOW)
    with pytest.raises(ValueError):
        tunables.rollback(conn, ch["id"], reason="x")
    tunables.approve(conn, ch["id"], now=NOW)
    with pytest.raises(ValueError):
        tunables.approve(conn, ch["id"], now=NOW)


def test_auto_guard_rolls_back_on_failure_spike(conn):
    ch = tunables.propose(conn, "cost_guard.max_rows", 4, "r", now=NOW)
    tunables.approve(conn, ch["id"], now=NOW)
    for i in range(25):
        conn.execute(
            "INSERT INTO scheduler_job_runs(job_id, started_at, status) VALUES(?,?,?)",
            ("harvest_hermes", _iso(NOW + timedelta(hours=1, seconds=i)), "error"))
    conn.commit()
    # 生效不足 24h：不判
    assert tunables.auto_guard(conn, now=NOW + timedelta(hours=2)) == []
    out = tunables.auto_guard(conn, now=NOW + timedelta(hours=30))
    assert len(out) == 1 and out[0]["status"] == "rolled_back"
    assert "auto_guard" in out[0]["rollback_reason"]
    assert tunables.get(conn, "cost_guard.max_rows") == 8


def _app(tmp_path):
    return create_app(db_path=str(tmp_path / "t.db"), internal_token="tok",
                      console_token="ctok")


async def test_tunables_api_auth_and_flow(tmp_path):
    app = _app(tmp_path)
    hdr = {"Authorization": "Bearer ctok"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/api/v1/tunables")
        assert r.status_code == 401
        r = await c.get("/api/v1/tunables", headers=hdr)
        assert r.status_code == 200
        names = [t["name"] for t in r.json()["catalog"]]
        assert "cost_guard.max_rows" in names
        r = await c.post("/api/v1/tunables/propose",
                         json={"name": "cost_guard.max_rows", "value": 4,
                               "reason": "收紧"}, headers=hdr)
        assert r.status_code == 200, r.text
        cid = r.json()["id"]
        r = await c.post("/api/v1/tunables/decide",
                         json={"id": cid, "action": "approve"}, headers=hdr)
        assert r.status_code == 200 and r.json()["status"] == "active"
        r = await c.post("/api/v1/tunables/decide",
                         json={"id": cid, "action": "rollback", "reason": "回滚"},
                         headers=hdr)
        assert r.status_code == 200 and r.json()["status"] == "rolled_back"
        # 非法入参
        r = await c.post("/api/v1/tunables/propose",
                         json={"name": "na.me", "value": 1, "reason": "x"},
                         headers=hdr)
        assert r.status_code == 422
        r = await c.post("/api/v1/tunables/decide",
                         json={"id": cid, "action": "bogus"}, headers=hdr)
        assert r.status_code == 422
        r = await c.post("/api/v1/tunables/decide",
                         json={"id": 9999, "action": "approve"}, headers=hdr)
        assert r.status_code == 404
        r = await c.post("/api/v1/tunables/propose",
                         json={"name": "cost_guard.max_rows", "value": 5,
                               "reason": "再提"}, headers=hdr)
        cid2 = r.json()["id"]
        r = await c.post("/api/v1/tunables/decide",
                         json={"id": cid2, "action": "reject"}, headers=hdr)
        assert r.status_code == 422      # 拒绝必须带理由
