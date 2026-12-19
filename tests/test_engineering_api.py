"""Engineering Console V1 API 测试：console_token 鉴权、只读、快照健康、控制台问题联动。"""
import json

import httpx

from hub import engineering
from hub.app import create_app


def _repo_files():
    return {
        "graph.json": json.dumps({
            "version": 1,
            "code_repo": {"url": "https://gitee.com/davesun/agent-hub", "branch": "master"},
            "diagrams": [{
                "id": "arch", "title": "Arch",
                "nodes": [{"id": "HUB-A", "label": "A", "kind": "module"}],
                "edges": [],
            }],
        }, ensure_ascii=False),
        "modules/HUB-A.md": (
            "---\nid: HUB-A\ntype: module\ntitle: 模块 A\nstatus: implemented\n"
            "evidence_level: implemented_verified\nsummary: s\n"
            "source_files:\n  - src/hub/engineering.py\n"
            "tests:\n  - tests/test_engineering.py\n"
            "jobs: []\nrelated_adrs:\n  - ADR-001\nreviewed_at: 2026-12-19\n"
            "---\n\n# HUB-A\n\n正文\n"),
        "adr/ADR-001.md": (
            "---\nid: ADR-001\ntype: adr\ntitle: 决策\ntype: adr\nstatus: accepted\n"
            "date: 2026-12-19\nevidence_level: implemented_verified\n"
            "summary: s\nrelated_modules:\n  - HUB-A\n"
            "evidence:\n  - test:tests/test_engineering.py\nreviewed_at: 2026-12-19\n"
            "---\n\n# ADR-001\n\n正文\n"),
    }


def _runner(payload, rc=0):
    calls = []

    def run(cmd):
        calls.append(cmd)
        out = payload if isinstance(payload, str) else json.dumps(payload)
        return rc, out, ""
    run.calls = calls
    return run


def _snap(files=None, exists=True):
    return {"ok": True, "root": "/vault/eng", "exists": exists,
            "commit": "deadbeef", "files": files or _repo_files(), "errors": []}


def _app(tmp_path, runner):
    return create_app(db_path=str(tmp_path / "t.db"), internal_token="tok",
                      console_token="ctok",
                      engineering_runner=runner,
                      engineering_cache_ttl=0)


_HDR = {"Authorization": "Bearer ctok"}


async def test_engineering_endpoints_require_console_token(tmp_path):
    app = _app(tmp_path, _runner(_snap()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        for path in ("/api/v1/engineering/graph",
                     "/api/v1/engineering/modules",
                     "/api/v1/engineering/health"):
            r = await c.get(path)
            assert r.status_code == 401, path
            r = await c.get(path, headers={"Authorization": "Bearer tok"})
            assert r.status_code == 401, path
            r = await c.get(path, headers={"Authorization": "Bearer wrong"})
            assert r.status_code == 401, path


async def test_engineering_graph_and_modules_shape(tmp_path):
    app = _app(tmp_path, _runner(_snap()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/api/v1/engineering/graph", headers=_HDR)
        assert r.status_code == 200, r.text
        g = r.json()
        assert g["vault_commit"] == "deadbeef"
        assert g["diagrams"][0]["id"] == "arch"
        assert g["code_repo"]["branch"] == "master"

        r = await c.get("/api/v1/engineering/modules", headers=_HDR)
        assert r.status_code == 200, r.text
        m = r.json()
        assert m["modules"][0]["id"] == "HUB-A"
        assert m["modules"][0]["code_links"][0]["url"].endswith(
            "/blob/master/src/hub/engineering.py")
        assert m["adrs"][0]["id"] == "ADR-001"
        assert "正文" in m["modules"][0]["body"]

        # 只读：没有 POST 写入口
        for path in ("/api/v1/engineering/graph",
                     "/api/v1/engineering/modules",
                     "/api/v1/engineering/health"):
            r = await c.post(path, headers=_HDR, json={})
            assert r.status_code == 405, path


async def test_engineering_health_unknown_then_snapshot(tmp_path):
    app = _app(tmp_path, _runner(_snap()))
    conn = app.state.conn
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/api/v1/engineering/health", headers=_HDR)
        assert r.status_code == 200
        assert r.json()["status"] == "unknown"

    engineering.store_snapshot(conn, {
        "generated_at": "2026-12-19T00:00:00Z", "vault_commit": "deadbeef",
        "status": "fail", "counts": {"high": 1}, "checked": {},
        "findings": [{"rule": "SOURCE_MISSING", "severity": "high",
                      "target": "modules/HUB-A.md", "message": "missing"}],
    })
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/api/v1/engineering/health", headers=_HDR)
        assert r.status_code == 200
        h = r.json()
        assert h["status"] == "fail" and h["findings"][0]["rule"] == "SOURCE_MISSING"

        # 控制台总览 problems 联动显示
        r = await c.get("/api/v1/status", headers=_HDR)
        assert r.status_code == 200
        problems = r.json()["overview"]["problems"]
        assert any("工程文档健康检查失败" in p for p in problems)


async def test_engineering_vault_unavailable_returns_503(tmp_path):
    app = _app(tmp_path, _runner("", rc=255))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/api/v1/engineering/graph", headers=_HDR)
        assert r.status_code == 503
        assert "ssh_failed" in r.json()["detail"]
        r = await c.get("/api/v1/engineering/modules", headers=_HDR)
        assert r.status_code == 503
        # health 读 kv_config，不因 Vault 不可达而挂
        r = await c.get("/api/v1/engineering/health", headers=_HDR)
        assert r.status_code == 200 and r.json()["status"] == "unknown"


async def test_engineering_dir_missing_returns_503(tmp_path):
    app = _app(tmp_path, _runner(_snap(exists=False)))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        r = await c.get("/api/v1/engineering/graph", headers=_HDR)
        assert r.status_code == 503
        assert "engineering_dir_missing" in r.json()["detail"]
