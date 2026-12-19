import json

from hub import health
from hub.service import build_scheduler


class FakeRunner:
    def __init__(self, rc=0, out="", err=""):
        self.rc, self.out, self.err = rc, out, err
        self.calls = []

    def __call__(self, cmd):
        self.calls.append(cmd)
        return self.rc, self.out, self.err


def _job(name="job", script="x.py", nxt="2099-01-01T22:00:00+08:00",
         state="scheduled", paused_at=None, enabled=True):
    return {"name": name, "script": script, "next_run_at": nxt,
            "state": state, "last_status": "ok",
            "last_run_at": "2026-12-07T22:00:32+08:00", "failure_streak": 0,
            "paused_at": paused_at, "enabled": enabled}


def _probe_out(jobs=6, enabled=6, reflect=None, sched=None):
    if sched is None:
        sched = [_job(name="每日22点反思", script="fanshi_prefetch.py")]
        sched += [_job(name="job%d" % i) for i in range(max(0, jobs - 1))]
    if reflect is None:
        reflect = [s for s in sched
                   if s["script"] in health.REFLECT_SCRIPTS
                   or health.REFLECT_NAME_HINT in (s.get("name") or "")]
    return json.dumps({"jobs": jobs, "enabled": enabled,
                       "reflects": reflect, "sched": sched},
                      ensure_ascii=False)


def test_probe_ok_uses_ssh():
    r = FakeRunner(out=_probe_out())
    alive, detail = health.probe_claw({}, runner=r)
    assert alive is True
    assert detail["jobs"] == 6
    assert r.calls[0][0] == "ssh"
    assert "BatchMode=yes" in r.calls[0]


def test_probe_ssh_failed():
    alive, detail = health.probe_claw(
        {}, runner=FakeRunner(rc=255, err="Permission denied"))
    assert alive is False
    assert detail["reason"] == "ssh_failed"


def test_probe_scheduler_stalled():
    stale = [_job(name="job%d" % i, nxt="2020-01-01T22:00:00+08:00")
             for i in range(3)]
    alive, detail = health.probe_claw(
        {}, runner=FakeRunner(out=_probe_out(sched=stale)))
    assert alive is False
    assert detail["reason"] == "scheduler_stalled"


def test_probe_paused_job_is_alive():
    sched = [_job(name="每日22点反思", script="fanshi_prefetch.py",
                  nxt=None, state="paused",
                  paused_at="2026-12-08T10:00:00+08:00")]
    alive, detail = health.probe_claw(
        {}, runner=FakeRunner(out=_probe_out(sched=sched)))
    assert alive is True, "主动暂停不算故障"
    assert detail["note"] == "reflect_job_not_scheduled"


def test_probe_unparsable():
    alive, detail = health.probe_claw({}, runner=FakeRunner(out="not json"))
    assert alive is False
    assert detail["reason"] == "unparsable"


# --- 12-08 误报回归：claw 删掉反思作业后，hub 连发 4 条存活告警 -------------------

def test_probe_no_reflect_job_is_alive():
    """反思作业被删/改名 ≠ 故障：其它作业在跑就判存活。"""
    sched = [_job(name="每日12点AI新闻", script="ai_news_trending.py")]
    alive, detail = health.probe_claw(
        {}, runner=FakeRunner(out=_probe_out(sched=sched)))
    assert alive is True, "作业增删不该被当成故障（12-08 误报回归）"
    assert detail["note"] == "no_reflect_job"
    assert detail["scheduled_future"]


def test_probe_meta_prefetch_counts_as_reflect():
    sched = [_job(name="每日21点30元认知反思", script="meta_prefetch.py")]
    alive, detail = health.probe_claw(
        {}, runner=FakeRunner(out=_probe_out(sched=sched)))
    assert alive is True
    assert detail.get("note") != "no_reflect_job", "meta_prefetch.py 应被认作反思作业"
    assert detail["reflects"] and detail["reflects"][0]["script"] == "meta_prefetch.py"


def test_probe_reflect_name_hint_counts_as_reflect():
    sched = [_job(name="每日21点30元认知反思", script="whatever.py")]
    alive, detail = health.probe_claw(
        {}, runner=FakeRunner(out=_probe_out(sched=sched)))
    assert alive is True
    assert detail.get("note") != "no_reflect_job", "名称含「反思」应被认作反思作业"


def test_probe_reflect_stale_but_other_job_future_is_alive():
    sched = [_job(name="每日22点反思", script="fanshi_prefetch.py",
                  nxt="2020-01-01T22:00:00+08:00"),
             _job(name="每日12点AI新闻", script="ai_news_trending.py")]
    alive, detail = health.probe_claw(
        {}, runner=FakeRunner(out=_probe_out(sched=sched)))
    assert alive is True, "有作业在跑就说明调度器活着"
    assert detail["scheduled_future"]


def test_probe_all_jobs_stale_is_dead():
    sched = [_job(name="每日22点反思", script="fanshi_prefetch.py",
                  nxt="2020-01-01T22:00:00+08:00"),
             _job(name="每日12点AI新闻", script="ai_news_trending.py",
                  nxt="2020-01-01T12:00:00+08:00")]
    alive, detail = health.probe_claw(
        {}, runner=FakeRunner(out=_probe_out(sched=sched)))
    assert alive is False
    assert detail["reason"] == "scheduler_stalled"


def test_reflect_scripts_cover_both_known_scripts():
    assert "fanshi_prefetch.py" in health.REFLECT_SCRIPTS
    assert "meta_prefetch.py" in health.REFLECT_SCRIPTS


def test_check_claw_records_debounces_and_recovers(conn):
    bad = FakeRunner(rc=255, err="down")
    r1 = health.check_claw(conn, {}, runner=bad)
    assert r1["alive"] is False and r1["fail_streak"] == 1
    assert r1["alert"] is None, "首次失败不告警（防抖）"

    r2 = health.check_claw(conn, {}, runner=bad)
    assert r2["fail_streak"] == 2
    assert r2["alert"] and "存活告警" in r2["alert"]

    good = FakeRunner(out=_probe_out())
    r3 = health.check_claw(conn, {}, runner=good)
    assert r3["alive"] is True and r3["fail_streak"] == 0
    assert r3["alert"] and "恢复" in r3["alert"]

    assert conn.execute("SELECT COUNT(*) FROM agent_health").fetchone()[0] == 3
    assert health.latest(conn)["alive"] is True


def test_notify_feishu_judges_exit_code():
    bad = FakeRunner(rc=1, err="boom")
    failed = health.notify_feishu({}, "hi", runner=bad)
    assert len(failed) == len(health.DEFAULT_TARGETS), "每个目标都要判退出码"
    assert all(f[1] == 1 for f in failed)

    ok = FakeRunner(rc=0)
    assert health.notify_feishu({}, "hi", runner=ok) == []


def test_clean_err_drops_otel_noise():
    err = ("[hermes-otel] common_attributes: key 'hermes.instance' is reserved\n"
           "[hermes-otel] ✓ Phoenix reachable\n"
           "hermes send: Feishu send failed: [230002] Bot/User can NOT be out of the chat.\n")
    assert health._clean_err(err).startswith("hermes send: Feishu send failed")


def test_scheduler_registers_heartbeat(conn):
    s = build_scheduler(conn, statedb_path="/nonexistent",
                        opts={"nightly_catchup": False})
    assert "claw_heartbeat" in [j.id for j in s.get_jobs()]
