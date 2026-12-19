"""Engineering Console V1 单元测试：解析、规则校验、快照、doc_guard 作业。"""
import asyncio
import json
from pathlib import Path

import pytest

from hub import engineering, jobs


@pytest.fixture(autouse=True)
def _clear_cache():
    engineering.clear_cache()
    yield
    engineering.clear_cache()


def _repo(tmp_path):
    root = tmp_path / "repo"
    (root / "src" / "hub").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)
    (root / "src" / "hub" / "a.py").write_text("# a\n", encoding="utf-8")
    (root / "tests" / "test_a.py").write_text("# test a\n", encoding="utf-8")
    return root


def _module(mid="HUB-A", *, status="implemented", evidence="implemented_verified",
            sources=("src/hub/a.py",), tests=("tests/test_a.py",), jobs_ref=(),
            adrs=(), reviewed="2026-12-19", extra=""):
    def lst(xs):
        return "\n".join("  - %s" % x for x in xs) if xs else " []"
    # 空列表用 `field: []` 表示，非空用块列表
    def field(name, xs):
        if not xs:
            return "%s: []" % name
        return "%s:\n%s" % (name, lst(xs))
    return (
        "---\n"
        "id: %s\n"
        "type: module\n"
        "title: 测试模块 %s\n"
        "status: %s\n"
        "evidence_level: %s\n"
        "summary: 测试摘要\n"
        "source_files:\n%s\n"
        "tests:\n%s\n"
        "%s\n"
        "%s\n"
        "reviewed_at: %s\n"
        "---\n\n# %s\n\n正文内容\n%s\n"
    ) % (mid, mid, status, evidence, lst(sources), lst(tests),
         field("jobs", jobs_ref), field("related_adrs", adrs), reviewed, mid, extra)


def _adr(aid="ADR-001", *, related=("HUB-A",), status="accepted",
         evidence="implemented_verified"):
    return (
        "---\n"
        "id: %s\n"
        "type: adr\n"
        "title: 测试决策\n"
        "status: %s\n"
        "date: 2026-12-19\n"
        "evidence_level: %s\n"
        "summary: 摘要\n"
        "related_modules:\n%s\n"
        "evidence:\n  - test:tests/test_a.py\n"
        "reviewed_at: 2026-12-19\n"
        "---\n\n# %s\n\n正文\n"
    ) % (aid, status, evidence, "\n".join("  - %s" % r for r in related), aid)


def _graph(nodes=None, edges=None, modules=("HUB-A",)):
    nodes = nodes if nodes is not None else [
        {"id": mid, "label": mid, "kind": "module", "x": 10, "y": 10}
        for mid in modules
    ]
    edges = edges if edges is not None else []
    return json.dumps({
        "version": 1,
        "code_repo": {"url": "https://gitee.com/davesun/agent-hub", "branch": "master"},
        "diagrams": [{"id": "arch", "title": "Arch", "nodes": nodes, "edges": edges}],
    }, ensure_ascii=False)


def _snap(files, exists=True, commit="abc123"):
    return {"ok": True, "root": "/vault/eng", "exists": exists,
            "commit": commit, "files": files, "errors": []}


def _valid_files(**overrides):
    files = {
        "graph.json": _graph(),
        "modules/HUB-A.md": _module("HUB-A"),
        "adr/ADR-001.md": _adr("ADR-001", related=("HUB-A",)),
    }
    files.update(overrides)
    return files


def _rules(model):
    return [f["rule"] for f in model["findings"]]


def _runner(payload=None, rc=0, err=""):
    calls = []

    def run(cmd):
        calls.append(cmd)
        out = payload if isinstance(payload, str) else json.dumps(payload or {})
        return rc, out, err
    run.calls = calls
    return run


def test_build_model_valid_ok(tmp_path):
    root = _repo(tmp_path)
    model = engineering.build_model(_snap(_valid_files()), repo_root=root,
                                    job_ids={"job_a"})
    assert model["available"] is True
    assert model["status"] == "ok", model["findings"]
    assert len(model["modules"]) == 1 and len(model["adrs"]) == 1
    m = model["modules"][0]
    assert m["id"] == "HUB-A" and "正文内容" in m["body"]
    assert m["code_links"][0]["url"] == (
        "https://gitee.com/davesun/agent-hub/blob/master/src/hub/a.py")
    assert model["diagrams"][0]["id"] == "arch"
    assert model["counts"] == {}


def test_duplicate_id_and_invalid_status_evidence(tmp_path):
    root = _repo(tmp_path)
    files = _valid_files(**{
        "modules/HUB-A.md": _module("HUB-A"),
        "modules/HUB-B.md": _module("HUB-A", status="bogus", evidence="weird"),
    })
    model = engineering.build_model(_snap(files), repo_root=root, job_ids=set())
    rules = _rules(model)
    assert "ID_DUPLICATE" in rules
    assert "STATUS_INVALID" in rules
    assert "EVIDENCE_INVALID" in rules
    assert model["status"] == "fail"


def test_missing_source_test_and_path_traversal(tmp_path):
    root = _repo(tmp_path)
    files = _valid_files(**{
        "modules/HUB-A.md": _module(
            "HUB-A",
            sources=("src/hub/a.py", "src/hub/missing.py", "../escape.py", "/etc/passwd"),
            tests=("tests/missing.py",),
        ),
    })
    model = engineering.build_model(_snap(files), repo_root=root, job_ids=set())
    rules = _rules(model)
    assert rules.count("SOURCE_MISSING") == 1
    assert rules.count("PATH_INVALID") == 2
    assert "TEST_MISSING" in rules
    assert model["status"] == "fail"


def test_refs_and_planned_as_implemented(tmp_path):
    root = _repo(tmp_path)
    files = _valid_files(**{
        "modules/HUB-A.md": _module("HUB-A", status="planned",
                                    evidence="implemented_verified",
                                    jobs_ref=("ghost_job",),
                                    adrs=("ADR-999",)),
        "adr/ADR-001.md": _adr("ADR-001", related=("HUB-MISSING",)),
    })
    model = engineering.build_model(_snap(files), repo_root=root, job_ids={"job_a"})
    rules = _rules(model)
    assert "PLANNED_AS_IMPLEMENTED" in rules
    assert "JOB_REF_MISSING" in rules
    assert "ADR_REF_MISSING" in rules
    assert "MODULE_REF_MISSING" in rules


def test_graph_validation_unknown_nodes_edges_and_unreferenced_module(tmp_path):
    root = _repo(tmp_path)
    nodes = [
        {"id": "HUB-A", "label": "A", "kind": "module"},
        {"id": "GHOST", "label": "G", "kind": "module"},
        {"id": "STEP-X", "label": "S", "kind": "step", "module": "HUB-NOPE"},
    ]
    edges = [{"from": "HUB-A", "to": "NOPE"}]
    files = _valid_files(**{
        "graph.json": _graph(nodes=nodes, edges=edges, modules=("HUB-A",)),
        "modules/HUB-B.md": _module("HUB-B",
                                    sources=("src/hub/a.py",),
                                    tests=("tests/test_a.py",)),
    })
    model = engineering.build_model(_snap(files), repo_root=root, job_ids=set())
    rules = _rules(model)
    assert "GRAPH_NODE_UNKNOWN" in rules
    assert "GRAPH_EDGE_UNKNOWN" in rules
    assert "MODULE_NOT_IN_GRAPH" in rules


def test_frontmatter_invalid_and_missing_graph(tmp_path):
    root = _repo(tmp_path)
    files = {
        "modules/HUB-A.md": "# no frontmatter\n",
        "adr/ADR-001.md": _adr("ADR-001", related=("HUB-A",)),
    }
    model = engineering.build_model(_snap(files), repo_root=root, job_ids=set())
    rules = _rules(model)
    assert "FRONTMATTER_INVALID" in rules
    assert "GRAPH_MISSING" in rules
    assert model["status"] == "fail"


def test_review_stale_and_invalid_date(tmp_path):
    root = _repo(tmp_path)
    files = _valid_files(**{
        "modules/HUB-A.md": _module("HUB-A", reviewed="2025-01-01"),
        "modules/HUB-B.md": _module("HUB-B", reviewed="not-a-date"),
        "graph.json": _graph(modules=("HUB-A", "HUB-B")),
    })
    model = engineering.build_model(_snap(files), repo_root=root, job_ids=set())
    rules = _rules(model)
    assert "REVIEW_STALE" in rules
    assert "REVIEW_INVALID" in rules
    # 仅 low 问题 → warn
    assert model["status"] == "warn"


def test_engineering_dir_missing(tmp_path):
    model = engineering.build_model(_snap({}, exists=False),
                                    repo_root=_repo(tmp_path), job_ids=set())
    assert model["available"] is False
    assert _rules(model) == ["ENGINEERING_DIR_MISSING"]
    with pytest.raises(engineering.EngineeringError) as ei:
        engineering.api_graph({"engineering_runner": _runner(_snap({}, exists=False))})
    assert ei.value.code == "engineering_dir_missing"


def test_snapshot_runner_cache_and_errors(tmp_path):
    root = _repo(tmp_path)
    payload = _snap(_valid_files())
    run = _runner(payload)
    opts = {"game_ssh": "root@game.test", "engineering_cache_ttl": 60}
    s1 = engineering.fetch_snapshot(opts, runner=run)
    s2 = engineering.fetch_snapshot(opts, runner=run)
    assert s1["commit"] == s2["commit"] == "abc123"
    assert len(run.calls) == 1
    cmd = " ".join(run.calls[0])
    assert "ssh" in run.calls[0][0] and "root@game.test" in run.calls[0]
    assert "20-Projects/PAOS/engineering" in cmd
    engineering.clear_cache()
    engineering.fetch_snapshot(opts, runner=run)
    assert len(run.calls) == 2

    with pytest.raises(engineering.EngineeringError) as ei:
        engineering.fetch_snapshot({"engineering_cache_ttl": 0},
                                   runner=_runner("", rc=255, err="boom"))
    assert ei.value.code == "ssh_failed"
    with pytest.raises(engineering.EngineeringError) as ei:
        engineering.fetch_snapshot({"engineering_cache_ttl": 0},
                                   runner=_runner("not-json"))
    assert ei.value.code == "unparsable"

    def boom(_cmd):
        raise OSError("ssh missing")
    with pytest.raises(engineering.EngineeringError) as ei:
        engineering.fetch_snapshot({"engineering_cache_ttl": 0}, runner=boom)
    assert ei.value.code == "probe_exception"


def test_run_checks_store_latest_roundtrip(tmp_path, conn):
    root = _repo(tmp_path)
    payload = _snap(_valid_files())
    res = engineering.run_checks({"engineering_runner": _runner(payload)},
                                 repo_root=root, job_ids=set())
    assert res["status"] == "ok" and res["checked"]["modules"] == 1
    empty = engineering.latest(conn)
    assert empty["status"] == "unknown" and empty["findings"] == []
    engineering.store_snapshot(conn, res)
    got = engineering.latest(conn)
    assert got["status"] == "ok" and got["vault_commit"] == "abc123"
    assert got["updated_at"]


def test_health_snapshot_corrupted_returns_unknown(conn):
    conn.execute(
        "INSERT OR REPLACE INTO kv_config(key,value,updated_at) VALUES(?,?,?)",
        (engineering.KV_SNAPSHOT, "not-json", "2026-12-19T00:00:00Z"))
    conn.commit()
    got = engineering.latest(conn)
    assert got["status"] == "unknown" and "损坏" in got["note"]


def test_doc_guard_job_writes_snapshot_and_alerts(tmp_path, conn, monkeypatch):
    root = _repo(tmp_path)
    # 构造一个 high 问题（source 缺失）确保触发告警
    files = _valid_files(**{
        "modules/HUB-A.md": _module("HUB-A", sources=("src/hub/missing.py",)),
    })
    payload = _snap(files)
    db_path = conn.execute("PRAGMA database_list").fetchone()[2]
    ctx = jobs.JobContext(conn=conn, opts={
        "engineering_runner": _runner(payload),
        "engineering_cache_ttl": 0,
        "code_root": str(root),
    }, db_path=db_path, statedb_path=str(tmp_path / "state.db"))
    alerts = []

    async def fake_send_async(conn_, level, source, title, body="", **kw):
        alerts.append({"level": level, "source": source, "title": title,
                       "body": body, **kw})
        return {"delivered": True}

    monkeypatch.setattr("hub.alerting.send_async", fake_send_async)
    out = asyncio.run(jobs.doc_guard(ctx))
    assert out["status"] == "fail"
    assert out["findings"] >= 1
    assert alerts and alerts[0]["source"] == "doc_guard"
    row = conn.execute("SELECT value FROM kv_config WHERE key=?",
                       (engineering.KV_SNAPSHOT,)).fetchone()
    assert row is not None
    snap = json.loads(row[0])
    assert snap["status"] == "fail"
    assert any(f["rule"] == "SOURCE_MISSING" for f in snap["findings"])
    assert any(s.id == "doc_guard" for s in jobs.JOBS)


def test_doc_guard_spec_registered():
    spec = next(s for s in jobs.JOBS if s.id == "doc_guard")
    assert spec.trigger == {"type": "cron", "hour": 7, "minute": 30}
    assert spec.stale_after_minutes == 1800
