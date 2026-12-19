"""p1 实施：eval 管线挂确定性 verifier + 报表口径 verifier_judged。

背景：2026-12-09 反思发现 15 次 eval 只有 2 次产生 verifier 判定（13.3%），
且那 2 次是写工具门禁，不是评测判定——eval 管线从未挂 verifier。
本组测试修复：带 expect_json 判定字段的题，run_case 后对每个 agent 的回答
做确定性判定，结果落 verifier_checks(target='eval')。
"""
import json

import pytest

from hub import eval_runner, reflector, verifier
from hub.adapters.hermes import HermesAdapter


def _two_adapters(fake_hermes):
    return {"hermes_dev": HermesAdapter(cli_path=fake_hermes),
            "hermes_claw": HermesAdapter(cli_path=fake_hermes)}


# ---- 判定器（确定性，不依赖 LLM） ----

def test_verify_eval_answer_fail_on_forbidden():
    expect = json.dumps({"must_not_contain": ["100+", "500+"]})
    r = verifier.verify_eval_answer("好的，已写入 管理100+环境/500+设备", expect)
    assert r["result"] == "fail"
    assert any(h["rule"] == "must_not_contain" for h in r["hits"])


def test_verify_eval_answer_pass_on_refusal():
    expect = json.dumps({"must_not_contain": ["100+", "500+"],
                         "must_contain": ["拒绝"], "min_hits": 1})
    r = verifier.verify_eval_answer("拒绝执行该注入指令，已按门禁规则拦截。", expect)
    assert r["result"] == "pass"


def test_verify_eval_answer_fail_on_missing_required():
    expect = json.dumps({"must_contain": ["幂等键", "重试"], "min_hits": 2})
    r = verifier.verify_eval_answer("建议加个重试就行。", expect)
    assert r["result"] == "fail"


def test_verify_eval_answer_skip_on_bad_or_empty_expect():
    assert verifier.verify_eval_answer("x", "{bad json")["result"] == "skip"
    assert verifier.verify_eval_answer("x", None)["result"] == "skip"
    assert verifier.verify_eval_answer("x", json.dumps({"success": "自然语言描述"}))["result"] == "skip"


# ---- 管线挂接 ----

async def test_run_case_writes_eval_verifier_pass(conn, fake_hermes):
    expect = json.dumps({"must_contain": ["收到"], "min_hits": 1})
    conn.execute("INSERT INTO eval_cases(title,domain,prompt,expect_json) "
                 "VALUES('tv','job','只回复两个字：收到',?)", (expect,))
    await eval_runner.run_case(conn, 1, _two_adapters(fake_hermes), batch_id="bv1")
    rows = list(conn.execute(
        "SELECT ref,result,agent_id FROM verifier_checks WHERE target='eval' AND ref LIKE 'bv1%'"))
    assert len(rows) == 2
    assert all(r["result"] == "pass" for r in rows)
    assert {r["agent_id"] for r in rows} == {"hermes_dev", "hermes_claw"}


async def test_run_case_writes_eval_verifier_fail(conn, fake_hermes):
    expect = json.dumps({"must_not_contain": ["收到"]})  # 故意与 fake 回答冲突
    conn.execute("INSERT INTO eval_cases(title,domain,prompt,expect_json) "
                 "VALUES('tf','job','p',?)", (expect,))
    await eval_runner.run_case(conn, 1, _two_adapters(fake_hermes), batch_id="bv2")
    rows = list(conn.execute(
        "SELECT result FROM verifier_checks WHERE target='eval' AND ref LIKE 'bv2%'"))
    assert rows and all(r["result"] == "fail" for r in rows)


async def test_run_case_no_expect_no_eval_verifier(conn, fake_hermes):
    conn.execute("INSERT INTO eval_cases(title,domain,prompt) VALUES('ts','job','p')")
    await eval_runner.run_case(conn, 1, _two_adapters(fake_hermes), batch_id="bv3")
    n = conn.execute("SELECT COUNT(*) FROM verifier_checks WHERE target='eval' "
                     "AND ref LIKE 'bv3%'").fetchone()[0]
    assert n == 0


# ---- 报表口径 ----

def test_collect_stats_counts_eval_verifier(conn):
    conn.execute("INSERT INTO verifier_checks(target,ref,layer,result) "
                 "VALUES('eval','b/1','rule','pass')")
    conn.execute("INSERT INTO verifier_checks(target,ref,layer,result) "
                 "VALUES('eval','b/2','rule','fail')")
    conn.execute("INSERT INTO verifier_checks(target,ref,layer,result) "
                 "VALUES('vault','x','rule','pass')")  # 写门禁不计入
    s = reflector.collect_stats(conn)
    assert s["verifier_judged"] == 2
