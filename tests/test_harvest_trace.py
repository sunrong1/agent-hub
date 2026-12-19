"""2026-12-10 P1-3：harvest 成本收割补 trace 对账。

诊断：spans(46) 与 model_calls(540) 的 8.5% 是伪指标——tracer 只在 eval_runner
打点，harvest 收割的选手调用无 trace 元数据，无法在 Phoenix 里做决策链路分析。
修法：_insert_usage 落库时同步写 hub.harvest span，用 source_ref 派生稳定 trace_id
保证幂等（重复收割不产生重复 span）。
"""
import sqlite3
import os

from hub import db as hubdb, harvest, trace


def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_harvest_writes_trace_span(tmp_path):
    """收割一条用量 → model_calls 与 spans 各落一条，且元数据一致。"""
    conn = hubdb.connect(str(tmp_path / "t.db"))
    hubdb.migrate(conn, os.path.join(os.path.dirname(__file__), "..", "migrations"))
    rows = [{"session_id": "s1", "model": "m1", "last_seen": 1700000000,
             "input_tokens": 100, "output_tokens": 20,
             "billing_provider": "p", "cost_status": "unknown"}]

    n = harvest._insert_usage(conn, rows, "hermes_statedb", "hermes_dev")

    assert n == 1
    mc = conn.execute("SELECT * FROM model_calls").fetchone()
    sp = conn.execute("SELECT * FROM spans WHERE name='hub.harvest'").fetchone()
    assert mc is not None and sp is not None
    attrs = __import__("json").loads(sp["attrs_json"])
    assert attrs["gen_ai.agent.name"] == "hermes_dev"
    assert attrs["gen_ai.request.model"] == "m1"
    assert attrs["gen_ai.usage.input_tokens"] == 100
    assert sp["agent_name"] == "hermes_dev"


def test_harvest_span_is_idempotent(tmp_path):
    """同一 source_ref 重复收割 → model_calls 与 spans 都不重复（INSERT OR IGNORE）。"""
    conn = hubdb.connect(str(tmp_path / "t.db"))
    hubdb.migrate(conn, os.path.join(os.path.dirname(__file__), "..", "migrations"))
    rows = [{"session_id": "s1", "model": "m1", "last_seen": 1700000000,
             "input_tokens": 100, "output_tokens": 20,
             "billing_provider": "p", "cost_status": "unknown"}]

    harvest._insert_usage(conn, rows, "hermes_statedb", "hermes_dev")
    harvest._insert_usage(conn, rows, "hermes_statedb", "hermes_dev")

    assert conn.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM spans WHERE name='hub.harvest'").fetchone()[0] == 1
