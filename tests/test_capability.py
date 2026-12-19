import json

from hub import capability


def _seed(conn):
    capability.ensure_seed(conn)
    row = conn.execute("SELECT value FROM kv_config WHERE key='capability'").fetchone()
    return json.loads(row["value"])


def test_defaults_cover_all_domains(conn):
    cap = _seed(conn)
    assert set(capability.ALL_DOMAINS) <= set(cap["dev"]["read"])
    assert set(capability.ALL_DOMAINS) <= set(cap["dev"]["write"])


def test_claw_cannot_write_job(conn):
    _seed(conn)
    allowed, reason = capability.check(conn, "claw", "job")
    assert reason == "domain_not_granted:job"
    assert allowed is True          # observe 模式：只记录不拦


def test_claw_can_write_life(conn):
    _seed(conn)
    allowed, reason = capability.check(conn, "claw", "life")
    assert (allowed, reason) == (True, "ok")


def test_enforce_blocks_claw_job(conn, monkeypatch):
    _seed(conn)
    monkeypatch.setenv("HUB_CAPABILITY_MODE", "enforce")
    allowed, reason = capability.check(conn, "claw", "job")
    assert allowed is False
    assert reason == "domain_not_granted:job"


def test_enforce_allows_claw_life(conn, monkeypatch):
    _seed(conn)
    monkeypatch.setenv("HUB_CAPABILITY_MODE", "enforce")
    allowed, reason = capability.check(conn, "claw", "life")
    assert (allowed, reason) == (True, "ok")


def test_unknown_agent_has_no_capability(conn, monkeypatch):
    _seed(conn)
    monkeypatch.setenv("HUB_CAPABILITY_MODE", "enforce")
    allowed, reason = capability.check(conn, "unknown", "life")
    assert allowed is False
    assert reason.startswith("no_capability_for_agent")


def test_kv_config_override(conn):
    _seed(conn)
    override = {"dev": {"read": ["job"], "write": ["job"]},
                "claw": {"read": ["job"], "write": ["job"]}}
    conn.execute("UPDATE kv_config SET value=? WHERE key='capability'",
                 (json.dumps(override, ensure_ascii=False),))
    conn.commit()
    cap = capability.load(conn)
    assert cap["dev"]["write"] == ["job"]
    allowed, reason = capability.check(conn, "dev", "life")
    assert reason == "domain_not_granted:life"