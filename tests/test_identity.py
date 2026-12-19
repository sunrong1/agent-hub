import os

from hub import identity


def _clear_tokens(monkeypatch):
    monkeypatch.delenv("HUB_TOKEN_DEV", raising=False)
    monkeypatch.delenv("HUB_TOKEN_CLAW", raising=False)


def test_resolve_ok(monkeypatch):
    monkeypatch.setenv("HUB_TOKEN_DEV", "tok-dev")
    agent, reason = identity.resolve("Bearer tok-dev", "dev")
    assert (agent, reason) == ("dev", "ok")


def test_resolve_missing(monkeypatch):
    _clear_tokens(monkeypatch)
    agent, reason = identity.resolve(None, "dev")
    assert agent is None and reason == "missing_authorization"


def test_resolve_not_bearer(monkeypatch):
    _clear_tokens(monkeypatch)
    agent, reason = identity.resolve("Basic abc", None)
    assert agent is None and reason == "not_bearer"


def test_resolve_unknown_token(monkeypatch):
    _clear_tokens(monkeypatch)
    monkeypatch.setenv("HUB_TOKEN_DEV", "tok-dev")
    agent, reason = identity.resolve("Bearer nope", "dev")
    assert agent is None and reason == "unknown_token"


def test_resolve_identity_mismatch(monkeypatch):
    monkeypatch.setenv("HUB_TOKEN_DEV", "tok-dev")
    agent, reason = identity.resolve("Bearer tok-dev", "claw")
    assert agent is None and reason == "identity_mismatch:claw"


def test_resolve_without_identity_header(monkeypatch):
    """身份头缺失时以 token 为准（不阻断，但审计里 executor 仍由 token 定）。"""
    monkeypatch.setenv("HUB_TOKEN_CLAW", "tok-claw")
    agent, reason = identity.resolve("Bearer tok-claw", None)
    assert (agent, reason) == ("claw", "ok")


def test_gate_observe_allows_unknown(monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "observe")
    assert identity.gate_write("unknown") is None


def test_gate_enforce_blocks_unknown(monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    err = identity.gate_write("unknown")
    assert err is not None and err["ok"] is False


def test_gate_enforce_allows_known(monkeypatch):
    monkeypatch.setenv("HUB_MCP_AUTH_MODE", "enforce")
    assert identity.gate_write("dev") is None


def test_current_agent_default_unknown():
    identity.set_current_agent(None)
    assert identity.current_agent() == "unknown"
