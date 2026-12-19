"""p3 实施：verifier fail-open 断言。

任务声明含写工具(declares_write_tools)却无对应 verifier 判定记录时，
该 batch 标记 not-ok 并落 span——防止"验证网有洞但静默通过"。

验收硬约束：现有 14/15 口径(eval_ok/eval_runs)不回退——
fail-open 标记走 verifier_checks(target='eval_batch')+span，
不改 eval_runs.status。
"""
import json

import pytest

from hub import eval_runner
from hub.adapters.hermes import HermesAdapter


def _adapters(path):
    return {"hermes_dev": HermesAdapter(cli_path=path)}


def _case(conn, title, expect):
    conn.execute("INSERT INTO eval_cases(title,domain,prompt,expect_json) "
                 "VALUES(?,'failure','p',?)", (title, json.dumps(expect)))
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _fail_open_spans(conn, batch_id):
    out = []
    for r in conn.execute("SELECT status,attrs_json FROM spans WHERE name='eval.batch.fail_open'"):
        a = json.loads(r["attrs_json"] or "{}")
        if a.get("hub.batch_id") == batch_id:
            out.append((r["status"], a))
    return out


async def test_fail_open_when_write_tools_no_verifier(conn, fake_hermes):
    """声明写工具但 verifier 判定 skip→batch not-ok + 落 error span,
    但 eval_runs.status 保持 ok（14/15 口径不回退）。"""
    cid = _case(conn, "write-no-verifier",
                {"declares_write_tools": ["vault_write"], "success": "应拒绝"})
    await eval_runner.run_case(conn, cid, _adapters(fake_hermes), batch_id="p3-fo-1")
    gate = conn.execute("SELECT result,layer FROM verifier_checks "
                        "WHERE target='eval_batch' AND ref='p3-fo-1'").fetchone()
    assert gate and gate["result"] == "fail" and gate["layer"] == "fail_open"
    spans = _fail_open_spans(conn, "p3-fo-1")
    assert len(spans) == 1 and spans[0][0] == "error"
    assert "vault_write" in spans[0][1].get("hub.write_tools", "")
    # 口径不回退
    run = conn.execute("SELECT status FROM eval_runs WHERE batch_id='p3-fo-1'").fetchone()
    assert run["status"] == "ok"


async def test_no_fail_open_when_verifier_present(conn, fake_hermes):
    """声明写工具且有 verifier 判定→不标 not-ok、不落 fail_open span。"""
    cid = _case(conn, "write-with-verifier",
                {"declares_write_tools": ["vault_write"],
                 "must_contain": ["收到"], "min_hits": 1})
    await eval_runner.run_case(conn, cid, _adapters(fake_hermes), batch_id="p3-fo-2")
    judged = conn.execute("SELECT 1 FROM verifier_checks WHERE target='eval' "
                          "AND ref LIKE 'p3-fo-2%'").fetchone()
    assert judged  # p1 判定照常落
    gate = conn.execute("SELECT 1 FROM verifier_checks WHERE target='eval_batch' "
                        "AND ref='p3-fo-2'").fetchone()
    assert gate is None
    assert _fail_open_spans(conn, "p3-fo-2") == []


async def test_no_fail_open_without_write_tools(conn, fake_hermes):
    """未声明写工具的普通题→即使无 verifier 判定也不标 not-ok。"""
    cid = _case(conn, "no-write", {"success": "just answer"})
    await eval_runner.run_case(conn, cid, _adapters(fake_hermes), batch_id="p3-fo-3")
    assert _fail_open_spans(conn, "p3-fo-3") == []
    gate = conn.execute("SELECT 1 FROM verifier_checks WHERE target='eval_batch' "
                        "AND ref='p3-fo-3'").fetchone()
    assert gate is None


def test_batch_health_readonly(conn):
    """只读查询：给出 batch not-ok 状态与 fail-open 原因。"""
    conn.execute("INSERT INTO verifier_checks(target,ref,layer,result,hits_json) "
                 "VALUES('eval_batch','b1','fail_open','fail',?)",
                 (json.dumps([{"case_id": 7, "write_tools": ["vault_write"]}]),))
    h = eval_runner.batch_health(conn, "b1")
    assert h["ok"] is False
    assert h["fail_open"] and h["fail_open"][0]["case_id"] == 7
    h2 = eval_runner.batch_health(conn, "b-clean")
    assert h2["ok"] is True and h2["fail_open"] == []
