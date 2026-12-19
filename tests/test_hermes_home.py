import stat
from hub.adapters.hermes import HermesAdapter

async def test_hermes_home_local_env_prefix(tmp_path):
    p = tmp_path / "fake_home.sh"
    p.write_text('#!/bin/sh\necho "${HERMES_HOME:-none}"\n')
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    r = await HermesAdapter(cli_path=str(p), hermes_home="/root/.hermes-eval").run("t")
    assert r.answer == "/root/.hermes-eval"

async def test_hermes_home_ssh_prefix(monkeypatch):
    captured = {}
    async def fake_exec(cmd, timeout_s, marker=None):
        if "cmd" not in captured:  # 只捕获主调用，忽略 usage 回读
            captured["cmd"] = cmd
        return "ok-out", "", 10, "ok"
    monkeypatch.setattr("hub.adapters.hermes._exec", fake_exec)
    a = HermesAdapter(cli_path="hermes", ssh_host="root@claw.sunrong.site",
                      hermes_home="/root/.hermes-eval")
    await a.run("t")
    remote = captured["cmd"][-1]
    assert remote.startswith("HERMES_HOME=/root/.hermes-eval ")
