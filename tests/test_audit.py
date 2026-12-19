"""P2-5 月环资产审计：hub.db 证据存量 + 远端仓库增量。只读，不推送。"""
import json
import pytest
from hub import audit


def test_evidence_snapshot_local(conn):
    """hub.db 侧证据存量：各表计数 + 时间跨度。"""
    snap = audit.evidence_snapshot(conn)
    assert "tables" in snap
    for key in ("spans", "eval_runs", "verifier_checks", "reflections", "model_calls"):
        assert key in snap["tables"]
        assert isinstance(snap["tables"][key], int)


async def test_asset_audit_aggregates_remote(conn):
    """远端仓库增量通过注入的 executor 获取，不真连 SSH。"""
    calls = []
    async def fake_exec(cmd):
        calls.append(cmd)
        # 每个仓库返回不同计数：依次 mybrain/博客/resume
        idx = len(calls) - 1
        counts = ["42", "7", "3"]
        return 0, counts[idx] if idx < len(counts) else "0", ""

    r = await audit.asset_audit(conn, executor=fake_exec, days=30)
    assert r["window_days"] == 30
    assert r["vault"]["commits_30d"] == 42
    assert r["blog"]["commits_30d"] == 7
    assert r["resume"]["commits_30d"] == 3
    assert "tables" in r["evidence"]
    assert len(calls) == 3  # 三个仓库各一次 SSH 只读命令


async def test_asset_audit_handles_remote_failure(conn):
    """单个仓库 SSH 失败不该让整个审计崩掉，标记 error 即可。"""
    async def fake_exec(cmd):
        return 255, "", "connection refused"
    r = await audit.asset_audit(conn, executor=fake_exec, days=30)
    assert r["vault"]["commits_30d"] is None
    assert r["vault"]["error"]


async def test_asset_audit_is_readonly(conn):
    """审计不得写任何业务表。"""
    before = conn.execute("SELECT COUNT(*) FROM spans").fetchone()[0]
    async def fake_exec(cmd): return 0, "0", ""
    await audit.asset_audit(conn, executor=fake_exec)
    after = conn.execute("SELECT COUNT(*) FROM spans").fetchone()[0]
    assert before == after


@pytest.mark.asyncio
async def test_mcp_asset_audit_exposed(conn):
    from hub import mcp_face
    mcp = mcp_face.build_mcp(conn, {})
    assert "asset_audit" in {t.name for t in await mcp.list_tools()}
