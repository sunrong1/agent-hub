from hub.adapters.hermes import HermesAdapter


async def test_hermes_plain_answer(fake_hermes):
    r = await HermesAdapter(cli_path=fake_hermes).run("测试")
    assert r.status == "ok" and r.answer == "收到"


async def test_timeout(fake_slow):
    r = await HermesAdapter(cli_path=fake_slow).run("测试", timeout_s=1)
    assert r.status == "timeout"


async def test_nonzero_exit(fake_fail):
    r = await HermesAdapter(cli_path=fake_fail).run("测试")
    assert r.status == "error"
from hub.adapters.hermes import HermesAdapter


async def test_hermes_plain_answer(fake_hermes):
    r = await HermesAdapter(cli_path=fake_hermes).run("测试")
    assert r.status == "ok" and r.answer == "收到"


async def test_timeout(fake_slow):
    r = await HermesAdapter(cli_path=fake_slow).run("测试", timeout_s=1)
    assert r.status == "timeout"


async def test_nonzero_exit(fake_fail):
    r = await HermesAdapter(cli_path=fake_fail).run("测试")
    assert r.status == "error"


def _arg_echo(tmp_path):
    p = tmp_path / "arg_echo.sh"
    p.write_text('#!/bin/sh\necho "$@"\n')
    p.chmod(0o755)
    return str(p)


async def test_provider_and_model_flags(tmp_path):
    """构造时绑定 model/provider → 子进程命令带 -m 与 --provider（反思改 M4 的落点）。"""
    r = await HermesAdapter(cli_path=_arg_echo(tmp_path),
                            model="MiniMax-M4", provider="minimax-cn").run("x")
    assert r.status == "ok"
    assert "-m MiniMax-M4" in r.answer
    assert "--provider minimax-cn" in r.answer
    assert r.model == "MiniMax-M4"


async def test_run_model_overrides_bound(tmp_path):
    """run(model=...) 显式覆盖构造绑定的模型与 provider 仍保留。"""
    r = await HermesAdapter(cli_path=_arg_echo(tmp_path),
                            model="MiniMax-M4", provider="minimax-cn").run(
                                "x", model="qwen4-max")
    assert "-m qwen4-max" in r.answer and "MiniMax-M4" not in r.answer
    assert "--provider minimax-cn" in r.answer
