import json
import sqlite3

from hub import harvest


def _src(tmp_path):
    p = str(tmp_path / "state.db")
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE session_model_usage (session_id TEXT, model TEXT, billing_provider TEXT, input_tokens INT, output_tokens INT, estimated_cost_usd REAL, last_seen INT)")
    c.execute("INSERT INTO session_model_usage VALUES('s1','m','minimax-cn',100,3,0.01,1000)")
    c.commit(); c.close()
    return p


def _src_full(tmp_path):
    p = str(tmp_path / "state_full.db")
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE session_model_usage (session_id TEXT, model TEXT, "
              "billing_provider TEXT, input_tokens INT, output_tokens INT, "
              "cache_read_tokens INT, cache_write_tokens INT, reasoning_tokens INT, "
              "estimated_cost_usd REAL, cost_status TEXT, last_seen INT)")
    c.execute("INSERT INTO session_model_usage VALUES('s2','m2','minimax-cn',10,2,"
              "500,0,7,0.0,'unknown',2000)")
    c.commit(); c.close()
    return p


def test_harvest_dedup(conn, tmp_path):
    p = _src(tmp_path)
    assert harvest.harvest_hermes(conn, p) == 1
    assert harvest.harvest_hermes(conn, p) == 0
    assert conn.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0] == 1


def test_harvest_new_snapshot(conn, tmp_path):
    """2026-12-11 修正：同桶累计快照刷新是覆盖，不是插新行（旧断言==2是错的）。"""
    p = _src(tmp_path)
    harvest.harvest_hermes(conn, p)
    c = sqlite3.connect(p)
    c.execute("UPDATE session_model_usage SET last_seen=2000, input_tokens=200")
    c.commit(); c.close()
    harvest.harvest_hermes(conn, p)
    rows = conn.execute("SELECT prompt_tokens FROM model_calls").fetchall()
    assert len(rows) == 1 and rows[0]["prompt_tokens"] == 200


def test_harvest_agent_is_hermes_dev(conn, tmp_path):
    harvest.harvest_hermes(conn, _src(tmp_path))
    row = conn.execute("SELECT agent, source FROM model_calls").fetchone()
    assert row["agent"] == "hermes_dev"
    assert row["source"] == "hermes_statedb"


def test_harvest_keeps_cache_and_reasoning_tokens(conn, tmp_path):
    harvest.harvest_hermes(conn, _src_full(tmp_path))
    row = conn.execute("SELECT cache_read_tokens, reasoning_tokens, cost_status "
                       "FROM model_calls").fetchone()
    assert row["cache_read_tokens"] == 500
    assert row["reasoning_tokens"] == 7
    assert row["cost_status"] == "unknown"


def _claw_payload():
    return json.dumps([{
        "session_id": "local-abc", "model": "MiniMax-M3.1-Flash",
        "billing_provider": "minimax-cn", "input_tokens": 100, "output_tokens": 50,
        "cache_read_tokens": 900, "cache_write_tokens": 0, "reasoning_tokens": 12,
        "estimated_cost_usd": 0.0, "cost_status": "unknown", "last_seen": 1796715549.75,
    }])


def test_harvest_claw_inserts_claw_agent(conn):
    seen = {}

    def fake(cmd):
        seen["cmd"] = cmd
        return 0, _claw_payload(), ""

    n = harvest.harvest_claw(conn, {}, runner=fake)
    assert n == 1
    row = conn.execute("SELECT agent, source, prompt_tokens, cache_read_tokens "
                       "FROM model_calls").fetchone()
    assert row["agent"] == "hermes_claw"
    assert row["source"] == "hermes_statedb_claw"
    assert row["prompt_tokens"] == 100
    assert row["cache_read_tokens"] == 900
    # 只读边界：远端命令以 mode=ro 打开源库
    assert "mode=ro" in seen["cmd"][-1]


def test_harvest_claw_dedup(conn):
    def fake(cmd):
        return 0, _claw_payload(), ""

    assert harvest.harvest_claw(conn, {}, runner=fake) == 1
    assert harvest.harvest_claw(conn, {}, runner=fake) == 0


def test_harvest_claw_ssh_failure_raises(conn):
    def fake(cmd):
        return 255, "", "connection refused"

    try:
        harvest.harvest_claw(conn, {}, runner=fake)
    except RuntimeError as e:
        assert "ssh failed" in str(e)
    else:
        raise AssertionError("ssh failure must raise")


def test_harvest_claw_unparsable_raises(conn):
    def fake(cmd):
        return 0, "not json", ""

    try:
        harvest.harvest_claw(conn, {}, runner=fake)
    except RuntimeError as e:
        assert "unparsable" in str(e)
    else:
        raise AssertionError("unparsable payload must raise")
