"""game 主机探针 + 基础设施链路证据（动态化）测试。"""
import json

from hub import host_probe


class FakeRunner:
    def __init__(self, rc=0, out="", err=""):
        self.rc, self.out, self.err = rc, out, err
        self.calls = []

    def __call__(self, cmd):
        self.calls.append(cmd)
        return self.rc, self.out, self.err


def _game_out(**kw):
    d = {"repo_exists": True, "dirty": 0, "head": "9c0dbed",
         "last_commit_at": "2026-12-17T08:46:28+08:00",
         "ahead": 0, "behind": 0, "fetch_at": "2026-12-17T00:00:03Z"}
    d.update(kw)
    return json.dumps(d)


def test_probe_game_ok_uses_ssh():
    r = FakeRunner(out=_game_out())
    alive, detail = host_probe.probe_game({}, runner=r)
    assert alive is True
    assert detail["repo_exists"] is True and detail["dirty"] == 0
    assert r.calls[0][0] == "ssh" and "BatchMode=yes" in r.calls[0]


def test_probe_game_ssh_failed():
    alive, detail = host_probe.probe_game(
        {}, runner=FakeRunner(rc=255, err="Permission denied"))
    assert alive is False and detail["reason"] == "ssh_failed"


def test_probe_game_unparsable():
    alive, detail = host_probe.probe_game(
        {}, runner=FakeRunner(out="not json"))
    assert alive is False and detail["reason"] == "unparsable"


def test_check_game_records_debounces_and_recovers(conn, monkeypatch):
    bad = FakeRunner(rc=255, err="down")
    r1 = host_probe.check_game(conn, {}, runner=bad)
    assert r1["alive"] is False and r1["fail_streak"] == 1 and r1["alert"] is None
    r2 = host_probe.check_game(conn, {}, runner=bad)
    assert r2["fail_streak"] == 2 and r2["alert"] and "存活告警" in r2["alert"]
    good = FakeRunner(out=_game_out())
    r3 = host_probe.check_game(conn, {}, runner=good)
    assert r3["alive"] is True and r3["fail_streak"] == 0 and "恢复" in r3["alert"]
    assert host_probe.latest(conn, "game")["alive"] is True
    assert conn.execute("SELECT COUNT(*) FROM host_probes").fetchone()[0] == 3


def test_console_infra_game_healthy_and_links_dynamic(conn):
    import datetime as dt
    from hub import console_status
    now = dt.datetime.now(dt.timezone.utc)
    recent = (now - dt.timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    host_probe.check_game(
        conn, {}, runner=FakeRunner(out=_game_out()),
        now=now - dt.timedelta(minutes=2))
    # harvest_claw 最近成功：5 分钟前
    started = (now - dt.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO scheduler_job_runs(job_id, started_at, finished_at, status, "
        "duration_ms, error) VALUES(?,?,?,?,?,?)",
        ("harvest_claw", started, started, "ok", 980, None))
    conn.commit()
    st = console_status.build_status(conn)
    game = [s for s in st["infrastructure"]["servers"] if s["name"] == "game"][0]
    assert game["status"] == "healthy"
    assert "Vault" in game["evidence"] and "9c0dbed" in game["evidence"]
    assert game["checked_at"] == recent
    links = st["infrastructure"]["links"]
    l1 = [l for l in links if l["to"] == "hermes@claw"][0]
    assert l1["status"] == "healthy" and started in l1["evidence"]
    assert any(l["to"].startswith("game") for l in links), "game 探针链路也应出现"


def test_console_infra_link_stale_when_harvest_old(conn):
    from hub import console_status
    import datetime as dt
    old_started = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO scheduler_job_runs(job_id, started_at, finished_at, status, "
        "duration_ms, error) VALUES(?,?,?,?,?,?)",
        ("harvest_claw", old_started, old_started, "ok", 1000, None))
    conn.commit()
    st = console_status.build_status(conn)
    l1 = [l for l in st["infrastructure"]["links"] if l["to"] == "hermes@claw"][0]
    assert l1["status"] == "stale"
