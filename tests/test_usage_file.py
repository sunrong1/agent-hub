import stat
from hub.adapters.hermes import HermesAdapter

FAKE = '''#!/bin/sh
prev=""
for a in "$@"; do
  if [ "$prev" = "--usage-file" ]; then
    printf '{"input_tokens": 1234, "output_tokens": 5, "model": "MiniMax-M3.1-Flash", "provider": "minimax-cn"}' > "$a"
  fi
  prev="$a"
done
echo "收到"
'''

async def test_usage_file_populates_tokens_and_real_model(tmp_path):
    p = tmp_path / "fake_usage.sh"
    p.write_text(FAKE)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    r = await HermesAdapter(cli_path=str(p)).run("t")
    assert r.status == "ok" and r.answer == "收到"
    assert r.prompt_tokens == 1234 and r.completion_tokens == 5
    assert r.model == "MiniMax-M3.1-Flash"

async def test_missing_usage_file_degrades_gracefully(tmp_path):
    p = tmp_path / "fake_plain.sh"
    p.write_text('#!/bin/sh\necho ok\n')
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    r = await HermesAdapter(cli_path=str(p)).run("t")
    assert r.status == "ok" and r.prompt_tokens is None
