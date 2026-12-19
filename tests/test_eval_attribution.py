"""p2 实施：失败 run 归因——eval_runs.trace_id 关联 span + 失败必落台账回归。

背景：2026-12-09 反思发现 eval_runs−eval_ok=1 的失败 run"无归因记录"，
根因假设是"未落 span 或未落台账"。实测证伪：失败既落了台账(status=timeout/error)
也落了 span(eval.run, status=error, hub.status)，但 eval_runs.trace_id 全 NULL,
台账与 span 没有关联键——这才是查无归因的真因。

本组测试修复：run_case 写入 trace_id；提供只读归因查询(给出 run_id+失败分类)；
历史失败 run 按 agent/model/status/时间 回填 trace_id。
"""
import pytest

from hub import eval_runner
from hub.adapters.hermes import HermesAdapter


def _adapters(path):
    return {"hermes_dev": HermesAdapter(cli_path=path)}


async def test_run_case_writes_trace_id(conn, fake_hermes):
    """每条 eval run 都带 trace_id，且能关联到 eval.run span。"""
    conn.execute("INSERT INTO eval_cases(title,domain,prompt) VALUES('t','job','p')")
    await eval_runner.run_case(conn, 1, _adapters(fake_hermes), batch_id="attr1")
    row = conn.execute(
        "SELECT trace_id,status FROM eval_runs WHERE batch_id='attr1'").fetchone()
    assert row["trace_id"] and len(row["trace_id"]) == 32
    span = conn.execute(
        "SELECT status,attrs_json FROM spans WHERE trace_id=? AND name='eval.run'",
        (row["trace_id"],)).fetchone()
    assert span is not None


async def test_failed_run_has_trace_id_and_error_span(conn, fake_fail):
    """失败必落台账且可归因——p2 核心回归：失败 run 有 trace_id，关联 error span。"""
    conn.execute("INSERT INTO eval_cases(title,domain,prompt) VALUES('t','job','p')")
    await eval_runner.run_case(conn, 1, _adapters(fake_fail), batch_id="attr2")
    row = conn.execute("SELECT * FROM eval_runs WHERE batch_id='attr2'").fetchone()
    assert row["status"] != "ok"
    assert row["trace_id"] and len(row["trace_id"]) == 32
    span = conn.execute(
        "SELECT status,attrs_json FROM spans WHERE trace_id=? AND name='eval.run'",
        (row["trace_id"],)).fetchone()
    assert span is not None
    assert span["status"] == "error"


def test_failed_run_attribution_returns_id_and_class(conn):
    """给出 run_id + 失败分类(timeout/crash)——p2 验收口径，只读。"""
    conn.execute("INSERT INTO eval_cases(title,domain,prompt) VALUES('t','job','p')")
    conn.execute("INSERT INTO eval_runs(case_id,batch_id,agent,model,prompt_version,status,trace_id,created_at) "
                 "VALUES(1,'a1','hermes','m','v1','timeout','abc123','2026-12-09T07:52:06.000Z')")
    conn.execute("INSERT INTO eval_runs(case_id,batch_id,agent,model,prompt_version,status,trace_id,created_at) "
                 "VALUES(1,'a2','hermes','m','v1','error','def456','2026-12-09T07:53:06.000Z')")
    conn.execute("INSERT INTO eval_runs(case_id,batch_id,agent,model,prompt_version,status,trace_id,created_at) "
                 "VALUES(1,'a3','hermes','m','v1','ok','fed321','2026-12-09T07:54:06.000Z')")
    conn.execute("INSERT INTO spans(trace_id,span_id,name,agent_name,status,start_ts,attrs_json) "
                 "VALUES('abc123','s1','eval.run','hermes','error','2026-12-09T07:52:06.000Z',?)",
                 ('{"hub.status":"timeout"}',))
    out = eval_runner.failed_run_attribution(conn)
    classes = {r["batch_id"]: r["class"] for r in out}
    assert classes == {"a1": "timeout", "a2": "crash"}  # ok 的不进归因
    a1 = [r for r in out if r["batch_id"] == "a1"][0]
    assert a1["trace_id"] == "abc123" and a1["span_status"] == "error"


def test_backfill_eval_trace_ids(conn):
    """历史失败 run 按 agent/model/status/时间 回填 trace_id，匹配不上不强行关联。"""
    conn.execute("INSERT INTO eval_cases(title,domain,prompt) VALUES('t','job','p')")
    # 历史 timeout run：created_at - latency ≈ span.start_ts
    conn.execute("INSERT INTO eval_runs(case_id,batch_id,agent,model,prompt_version,status,latency_ms,created_at) "
                 "VALUES(1,'old','hermes','m','v1','timeout',195000,'2026-12-09T07:55:21.000Z')")
    conn.execute("INSERT INTO spans(trace_id,span_id,name,agent_name,gen_ai_request_model,status,"
                 "start_ts,attrs_json) VALUES('deadbeef','s1','eval.run','hermes','m','error',"
                 "'2026-12-09T07:52:06.000Z',?)", ('{"hub.status":"timeout"}',))
    # 一条匹配不上的：无对应 span
    conn.execute("INSERT INTO eval_runs(case_id,batch_id,agent,model,prompt_version,status,latency_ms,created_at) "
                 "VALUES(1,'orphan','other','x','v1','error',1000,'2026-12-09T08:00:00.000Z')")
    n = eval_runner.backfill_eval_trace_ids(conn)
    assert n == 1
    row = conn.execute("SELECT trace_id FROM eval_runs WHERE batch_id='old'").fetchone()
    assert row["trace_id"] == "deadbeef"
    orphan = conn.execute("SELECT trace_id FROM eval_runs WHERE batch_id='orphan'").fetchone()
    assert orphan["trace_id"] is None
