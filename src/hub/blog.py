"""blog_write：公开内容门禁（六类敏感词）→ SSH 到 game 写博客仓库 + git add。
frontmatter 由调用方（Hermes）按博客规范组装，本工具只负责门禁与落盘。"""
import base64
import re
from datetime import datetime, timedelta, timezone

from hub import verifier
from hub.vault import _ssh_exec, _slug


async def blog_write(conn, title, content, *, executor=None, agent_id="unknown",
                     ssh_host="root@game.sunrong.site",
                     blog_root="/root/repos/sunrong1.github.io", category="dev"):
    executor = executor or _ssh_exec
    r = verifier.verify("blog", content)
    import json
    conn.execute(
        "INSERT INTO verifier_checks(target,ref,layer,result,hits_json,agent_id) "
        "VALUES('blog',?,'rule',?,?,?)",
        (title, r["result"], json.dumps(r["hits"], ensure_ascii=False), agent_id))
    conn.commit()
    if r["result"] == "fail":
        return {"ok": False, "hits": r["hits"]}
    rel = f"src/posts/{category}/{_slug(title)}.md"
    remote = (
        f"import pathlib,subprocess; p=pathlib.Path({blog_root!r})/{rel!r}; "
        f"p.parent.mkdir(parents=True,exist_ok=True); "
        f"p.write_text({content!r},encoding='utf-8'); "
        f"subprocess.run(['git','add',str(p)],cwd={blog_root!r},check=True)")
    payload = base64.b64encode(remote.encode("utf-8")).decode()
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
           ssh_host, f"echo {payload} | base64 -d | python3"]
    rc, out, err = await executor(cmd)
    if rc != 0:
        return {"ok": False, "error": err[-300:]}
    return {"ok": True, "path": rel}
