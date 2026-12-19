from hub.adapters.hermes import HermesAdapter
from hub import eval_runner


def _two_adapters(fake_hermes):
    """两个执行体：同产品不同实例，对应 hermes_dev / hermes_claw 的双发语义。"""
    return {"hermes_dev": HermesAdapter(cli_path=fake_hermes),
            "hermes_claw": HermesAdapter(cli_path=fake_hermes)}


async def test_run_case_records_triple(conn, fake_hermes):
    conn.execute("INSERT INTO eval_cases(title,domain,prompt) VALUES('t','job','只回复收到')")
    adapters = _two_adapters(fake_hermes)
    runs = await eval_runner.run_case(conn, 1, adapters, batch_id="b1", prompt_version="v1")
    assert len(runs) == 2
    rows = list(conn.execute("SELECT agent,model,prompt_version FROM eval_runs ORDER BY agent"))
    assert rows[0][2] == "v1" and rows[1][2] == "v1"
    assert {r[0] for r in rows} == {"hermes_dev", "hermes_claw"}


async def test_rerun_idempotent(conn, fake_hermes):
    conn.execute("INSERT INTO eval_cases(title,domain,prompt) VALUES('t','job','p')")
    adapters = _two_adapters(fake_hermes)
    await eval_runner.run_case(conn, 1, adapters, batch_id="b1")
    await eval_runner.run_case(conn, 1, adapters, batch_id="b1")
    n = conn.execute("SELECT COUNT(*) FROM eval_runs").fetchone()[0]
    assert n == 2


async def test_run_case_emits_spans(conn, fake_hermes):
    conn.execute("INSERT INTO eval_cases(title,domain,prompt) VALUES('t','job','p')")
    adapters = _two_adapters(fake_hermes)
    await eval_runner.run_case(conn, 1, adapters, batch_id="b2")
    rows = list(conn.execute("SELECT name,agent_name FROM spans ORDER BY agent_name"))
    assert len(rows) == 2 and all(r["name"] == "eval.run" for r in rows)
