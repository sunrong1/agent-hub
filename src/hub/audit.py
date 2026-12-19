"""P2-5 月环资产审计：只读聚合「存量证据 + 远端仓库增量」。

对应 ACTION_GUIDE 月环「资产审计：看存量不看流量」。
- hub.db 侧：各业务表存量（证据条数、span、评测、门禁等）
- 远端侧：mybrain/博客/resume 三个仓库的 git log 增量（SSH 到 game，只读）

设计红线：
1. 全链路只读——审计动作绝不写业务表（测试锁死）。
2. 不自动推送——只产出结构化快照，人/周环决定如何看待，符合「你只批准，不操劳」。
3. 远端失败降级——单仓库 SSH 失败只标记 error，不影响其他维度。
"""
import asyncio

# 仓库路径（game 机 /root/repos/，2026-12-11 探查确认）
REPOS = {
    "vault": "/root/repos/mybrain",
    "blog": "/root/repos/sunrong1.github.io",
    "resume": "/root/repos/resume",
}
DEFAULT_SSH = "root@game.sunrong.site"

# hub.db 里作为「存量证据」的表
EVIDENCE_TABLES = ("spans", "eval_runs", "eval_scores", "verifier_checks",
                   "reflections", "model_calls", "plans", "ingest_items")


def evidence_snapshot(conn) -> dict:
    """hub.db 证据存量。纯只读。"""
    tables = {}
    for t in EVIDENCE_TABLES:
        try:
            tables[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except Exception as e:
            tables[t] = None
    return {"tables": tables}


async def _ssh_exec(cmd):
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


def _count_cmd(path, days, ssh_host):
    """只读 git log：统计过去 days 天的提交数。"""
    git = f"cd {path} && git log --since='{days} days ago' --oneline | wc -l"
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            ssh_host, git]


async def _repo_delta(name, path, days, ssh_host, executor):
    rc, out, err = await executor(_count_cmd(path, days, ssh_host))
    if rc != 0:
        return {"commits_30d": None, "error": err.strip()[-200:] or f"ssh rc={rc}",
                "path": path}
    try:
        n = int(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"commits_30d": None, "error": "unparseable output", "path": path}
    return {"commits_30d": n, "path": path}


async def asset_audit(conn, opts=None, executor=None, days=30) -> dict:
    """聚合审计快照。executor 可注入以便测试；默认走 SSH 只读。"""
    opts = opts or {}
    executor = executor or _ssh_exec
    ssh_host = opts.get("vault_ssh", DEFAULT_SSH)
    deltas = {}
    for name, path in REPOS.items():
        deltas[name] = await _repo_delta(name, path, days, ssh_host, executor)
    return {
        "window_days": days,
        "evidence": evidence_snapshot(conn),
        "vault": deltas["vault"],
        "blog": deltas["blog"],
        "resume": deltas["resume"],
    }
