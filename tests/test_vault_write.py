from hub import vault

async def test_gate_blocks_and_logs(conn):
    calls = []
    async def fake_exec(cmd):
        calls.append(cmd); return 0, "", ""
    r = await vault.vault_write(conn, "job", "t", "管理100+环境 / 500+设备", executor=fake_exec)
    assert r["ok"] is False and r["hits"]
    assert calls == []
    row = conn.execute("SELECT result FROM verifier_checks").fetchone()
    assert row["result"] == "fail"

async def test_pass_writes_and_logs(conn):
    calls = []
    async def fake_exec(cmd):
        calls.append(cmd); return 0, "", ""
    r = await vault.vault_write(conn, "reading", "gVisor要点", "沙箱隔离笔记", executor=fake_exec)
    assert r["ok"] is True and r["path"].startswith("40-Resources/")
    assert len(calls) == 1
    assert conn.execute("SELECT result FROM verifier_checks").fetchone()["result"] == "pass"

async def test_remote_cmd_is_single_base64_string(conn):
    calls = []
    async def fake_exec(cmd):
        calls.append(cmd); return 0, "", ""
    await vault.vault_write(conn, "reading", "t", "内容", executor=fake_exec)
    cmd = calls[0]
    assert cmd[-1].count("base64 -d") == 1  # 远端命令必须是单字符串管道，避免shell拆词
    assert "python3 -c" not in cmd[-1]
