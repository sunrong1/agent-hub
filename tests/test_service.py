import asyncio
import sqlite3

from hub.service import build_scheduler


def _src(tmp_path):
    src = str(tmp_path / "state.db")
    c = sqlite3.connect(src)
    c.execute("CREATE TABLE session_model_usage (session_id TEXT, model TEXT, "
              "billing_provider TEXT, input_tokens INT, output_tokens INT, "
              "estimated_cost_usd REAL, last_seen INT)")
    c.execute("INSERT INTO session_model_usage VALUES('s1','m','minimax-cn',100,3,0.01,1000)")
    c.commit()
    c.close()
    return src


def test_scheduler_has_harvest_job(conn):
    s = build_scheduler(conn, statedb_path="/nonexistent")
    assert "harvest_hermes" in [j.id for j in s.get_jobs()]


def test_harvest_job_runs_off_main_thread(conn, tmp_path):
    """收割作业在 to_thread 里跑（sqlite 连接线程亲和性，12-08 踩过）。"""
    s = build_scheduler(conn, statedb_path=_src(tmp_path))
    func = s.get_job("harvest_hermes").func
    asyncio.run(func())
    assert conn.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0] == 1


def test_job_state_is_recorded(conn, tmp_path):
    s = build_scheduler(conn, statedb_path=_src(tmp_path))
    asyncio.run(s.get_job("harvest_hermes").func())
    st = conn.execute("SELECT * FROM scheduler_job_state "
                      "WHERE job_id='harvest_hermes'").fetchone()
    assert st is not None
    assert st["last_success_at"] is not None
    assert st["consecutive_failures"] == 0
    assert st["total_runs"] == 1


def test_failed_job_is_recorded_as_failure(conn):
    s = build_scheduler(conn, statedb_path="/nonexistent/state.db")
    asyncio.run(s.get_job("harvest_hermes").func())
    st = conn.execute("SELECT * FROM scheduler_job_state "
                      "WHERE job_id='harvest_hermes'").fetchone()
    assert st["consecutive_failures"] == 1
    assert st["last_failure_at"] is not None
    assert st["last_error"]


def test_claw_harvest_job_registered(conn):
    s = build_scheduler(conn, statedb_path="/nonexistent")
    assert "harvest_claw" in [j.id for j in s.get_jobs()]


def test_claw_harvest_job_can_be_disabled(conn):
    s = build_scheduler(conn, statedb_path="/nonexistent", opts={"claw_harvest": False})
    assert "harvest_claw" not in [j.id for j in s.get_jobs()]


async def test_periodic_jobs_have_wide_misfire_grace(conn):
    """周期作业必须给足补跑窗口，否则进程重启即丢任务。

    必须启动 scheduler 才能读到真实值：job_defaults 在 _real_add_job 时才落到 job 上。
    """
    s = build_scheduler(conn, statedb_path="/nonexistent")
    s.start()
    try:
        for j in s.get_jobs():
            if j.id == "nightly_plan_catchup":
                # 一次性 date 作业：启动即跑，窗口只需覆盖启动瞬间
                continue
            assert j.misfire_grace_time >= 3600, j.id
            assert j.coalesce is True
            assert j.max_instances == 1
    finally:
        s.shutdown(wait=False)


def test_catchup_job_exists(conn):
    """服务在 21:30 下线时 misfire 无效，必须有启动补跑 job。"""
    s = build_scheduler(conn, statedb_path="/nonexistent")
    assert s.get_job("nightly_plan_catchup") is not None
