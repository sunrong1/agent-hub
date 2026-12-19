import pytest

from hub import score


@pytest.fixture
def chain():
    return [
        {"provider": "minimax", "model": "MiniMax-M4",
         "base_url": "http://x/v1", "api_key": "k1"},
        {"provider": "qwen", "model": "qwen4-max",
         "base_url": "http://y/v1", "api_key": "k2"},
    ]


def test_chain_parses_env(monkeypatch):
    monkeypatch.setenv("HUB_JUDGE_CHAIN", "minimax:MiniMax-M4,qwen:qwen4-max")
    monkeypatch.setenv("MINIMAX_BASE_URL", "https://api.minimaxi.com/v1")
    monkeypatch.setenv("MINIMAX_API_KEY", "k")
    ch = score.chain()
    assert ch[0]["provider"] == "minimax" and ch[0]["model"] == "MiniMax-M4"
    assert ch[1]["provider"] == "qwen"
    assert ch[0]["base_url"] == "https://api.minimaxi.com/v1"


def test_chain_skips_unknown_provider(monkeypatch):
    monkeypatch.setenv("HUB_JUDGE_CHAIN", "nope:x,minimax:MiniMax-M4")
    monkeypatch.setenv("MINIMAX_API_KEY", "k")
    monkeypatch.setenv("MINIMAX_BASE_URL", "http://x")
    ch = score.chain()
    assert len(ch) == 1 and ch[0]["provider"] == "minimax"


def test_criteria_excludes_must_fail():
    assert score._criteria({"success": "a", "format": "b", "must_fail": ["x"]}) == ["success", "format"]
    assert score._criteria({}) == ["success"]


async def test_score_run_falls_back_to_second(conn, monkeypatch, chain):
    conn.execute("INSERT INTO eval_cases(id,title,domain,prompt,expect_json) VALUES(1,'t','infra','Q',?)",
                 ('{"success":"要覆盖三点","format":"300字内"}',))
    conn.execute("INSERT INTO eval_runs(id,case_id,batch_id,agent,model,prompt_version,answer,status)"
                 " VALUES(1,1,'b1','hermes_dev','m','v1','答案','ok')")
    conn.commit()

    calls = []

    async def fake(task, expect, answer, *, api_key, base_url, model, timeout_s=60):
        calls.append(model)
        if model == "MiniMax-M4":
            return {"status": "judge_error", "scores": []}
        return {"status": "ok", "scores": [
            {"criterion": "success", "score": 1, "reason": "覆盖三点"},
            {"criterion": "format", "score": 0, "reason": "超长"}]}

    monkeypatch.setattr(score.judge, "judge_answer", fake)
    r = await score.score_run(conn, 1, chain_override=chain)
    assert r["status"] == "ok" and r["judge"] == "qwen4-max"
    assert r["degraded"] and "minimax" in r["degraded"][0]
    assert calls == ["MiniMax-M4", "qwen4-max"]
    rows = list(conn.execute("SELECT criterion,score,judge_model,note FROM eval_scores WHERE run_id=1"))
    assert {(x[0], x[1]) for x in rows} == {("success", 1), ("format", 0)}
    assert all(x[2] == "qwen4-max" for x in rows)
    assert all("judge_degraded" in (x[3] or "") for x in rows)


async def test_score_run_all_fail_leaves_trace(conn, monkeypatch, chain):
    conn.execute("INSERT INTO eval_cases(id,title,domain,prompt,expect_json) VALUES(2,'t','infra','Q','{\"success\":\"x\"}')")
    conn.execute("INSERT INTO eval_runs(id,case_id,batch_id,agent,model,prompt_version,answer,status)"
                 " VALUES(2,2,'b2','hermes_dev','m','v1','答案','ok')")
    conn.commit()

    async def fail(*a, **k):
        return {"status": "judge_error", "scores": []}

    monkeypatch.setattr(score.judge, "judge_answer", fail)
    r = await score.score_run(conn, 2, chain_override=chain)
    assert r["status"] == "judge_error"
    row = conn.execute("SELECT criterion,score,note FROM eval_scores WHERE run_id=2").fetchone()
    assert row[1] == 0 and "judge_error" in row[2]


def test_pending_only_ok_and_unscored(conn):
    conn.execute("INSERT INTO eval_cases(id,title,domain,prompt) VALUES(3,'t','infra','Q')")
    for rid, st, batch in ((10, "ok", "b10"), (11, "timeout", "b11"), (12, "ok", "b12")):
        conn.execute("INSERT INTO eval_runs(id,case_id,batch_id,agent,model,prompt_version,answer,status)"
                     " VALUES(?,3,?,'hermes_dev','m','v1','A',?)", (rid, batch, st))
    conn.execute("INSERT INTO eval_scores(run_id,criterion,scored_by,score) VALUES(12,'success','judge',1)")
    conn.commit()
    assert score.pending_runs(conn) == [10]
