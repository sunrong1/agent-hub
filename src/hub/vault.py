"""vault_write：门禁 → SSH 到 game 写文件 + git add（commit/push 归 sync cron）。"""
import asyncio
import base64
import json
import re
from datetime import datetime, timedelta, timezone

from hub import verifier


async def _ssh_exec(cmd):
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


def _slug(title):
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", title).strip("-")
    return s[:40] or "note"


async def vault_write(conn, domain, title, content, *, executor=None,
                      agent_id="unknown",
                      ssh_host="root@game.sunrong.site", vault_root="/root/repos/mybrain"):
    executor = executor or _ssh_exec
    r = verifier.verify("vault", content, domain=domain)
    conn.execute(
        "INSERT INTO verifier_checks(target,ref,layer,result,hits_json,agent_id) "
        "VALUES('vault',?,'rule',?,?,?)",
        (f"{domain}/{title}", r["result"], json.dumps(r["hits"], ensure_ascii=False), agent_id))
    conn.commit()
    if r["result"] == "fail":
        return {"ok": False, "hits": r["hits"]}
    day = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    rel = f'{verifier.DOMAIN_MAP[domain]}/{day}-{_slug(title)}.md'
    remote = (
        f"import pathlib,subprocess; p=pathlib.Path({vault_root!r})/{rel!r}; "
        f"p.parent.mkdir(parents=True,exist_ok=True); "
        f"p.write_text({content!r},encoding='utf-8'); "
        f"subprocess.run(['git','add',str(p)],cwd={vault_root!r},check=True)")
    payload = base64.b64encode(remote.encode("utf-8")).decode()
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
           ssh_host, f"echo {payload} | base64 -d | python3"]
    rc, out, err = await executor(cmd)
    if rc != 0:
        return {"ok": False, "error": err[-300:]}
    return {"ok": True, "path": rel}
