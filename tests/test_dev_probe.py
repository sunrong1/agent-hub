"""hermes-dev 本机探针测试。

背景：控制台 hermes-dev 一直是 unknown——agent_health 只有 claw 的探针行
（health.check_claw 走 SSH 读 claw 的 cron/jobs.json），dev 没有任何心跳写入路径。
补齐方案：读 dev 本机 hermes gateway 的 cron ticker 心跳文件
（/root/.hermes/cron/ticker_heartbeat，内容 "<unix_ts> <pid>"），
存活 = 文件可读 + 时间戳新鲜 + pid 存活且 cmdline 含 hermes。
"""
import os
import time

from hub import health


def _ticker(tmp_path, ts, pid=0):
    p = tmp_path / "ticker_heartbeat"
    p.write_text("%s %s\n" % (ts, pid))
    return str(p)


def test_probe_dev_ok(tmp_path, monkeypatch):
    monkeypatch.setattr(health, "_pid_is_hermes", lambda pid: (True, ""))
    alive, detail = health.probe_dev(ticker_path=_ticker(tmp_path, time.time(), 1234))
    assert alive is True
    assert detail["age_s"] <= 5
    assert "reason" not in detail


def test_probe_dev_stale(tmp_path):
    alive, detail = health.probe_dev(
        ticker_path=_ticker(tmp_path, time.time() - 3600))
    assert alive is False and detail["reason"] == "ticker_stale"


def test_probe_dev_missing(tmp_path):
    alive, detail = health.probe_dev(ticker_path=str(tmp_path / "nope"))
    assert alive is False and detail["reason"] == "ticker_missing"


def test_probe_dev_unparsable(tmp_path):
    p = tmp_path / "ticker_heartbeat"
    p.write_text("not-a-number\n")
    alive, detail = health.probe_dev(ticker_path=str(p))
    assert alive is False and detail["reason"] == "unparsable"


def test_probe_dev_process_missing(tmp_path):
    alive, detail = health.probe_dev(
        ticker_path=_ticker(tmp_path, time.time(), 99999999))
    assert alive is False and detail["reason"] == "process_missing"


def test_probe_dev_pid_not_hermes(tmp_path):
    # pid 复用防线：进程活着但 cmdline 不含 hermes（这里用 pytest 自己的 pid）
    alive, detail = health.probe_dev(
        ticker_path=_ticker(tmp_path, time.time(), os.getpid()))
    assert alive is False and detail["reason"] == "pid_not_hermes"


def test_check_dev_records_debounces_and_recovers(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(health, "_pid_is_hermes", lambda pid: (True, ""))
    bad = _ticker(tmp_path, time.time() - 3600)
    r1 = health.check_dev(conn, {}, ticker_path=bad)
    assert r1["alive"] is False and r1["fail_streak"] == 1
    assert r1["alert"] is None, "首次失败不告警（防抖）"

    r2 = health.check_dev(conn, {}, ticker_path=bad)
    assert r2["fail_streak"] == 2
    assert r2["alert"] and "存活告警" in r2["alert"]

    good = _ticker(tmp_path, time.time(), 1234)
    r3 = health.check_dev(conn, {}, ticker_path=good)
    assert r3["alive"] is True and r3["fail_streak"] == 0
    assert r3["alert"] and "恢复" in r3["alert"]

    assert health.latest(conn, "dev")["alive"] is True
    # 不污染 claw 的探针序列
    assert health.latest(conn, "claw") is None


def test_console_dev_becomes_healthy(conn, tmp_path, monkeypatch):
    from hub import console_status
    monkeypatch.setattr(health, "_pid_is_hermes", lambda pid: (True, ""))
    health.check_dev(conn, {}, ticker_path=_ticker(tmp_path, time.time(), 1234))
    st = console_status.build_status(conn)
    dev = [a for a in st["agents"] if a["name"] == "hermes-dev"][0]
    assert dev["status"] == "healthy"
    assert dev["source"] == "agent_health 心跳"
