"""周报：评测矩阵 + judge-人工一致率(4周滚动,最小样本8) + 成本 + 门禁统计。"""
import asyncio
import json
import shlex


def weekly_report(conn) -> str:
    lines = ["[hub周报]"]
    lines.append("== 评测矩阵 ==")
    rows = conn.execute(
        "SELECT agent, model, COUNT(*) n, SUM(status='ok') ok, "
        "CAST(AVG(latency_ms) AS INT) lat FROM eval_runs "
        "GROUP BY agent, model ORDER BY agent").fetchall()
    if rows:
        for r in rows:
            rate = f"{r['ok']}/{r['n']}"
            lines.append(f"{r['agent']} @ {r['model']}: 成功{rate} 平均延迟{r['lat']}ms")
    else:
        lines.append("本周无评测运行")
    pairs = conn.execute(
        "SELECT j.score js, h.score hs FROM eval_scores j "
        "JOIN eval_scores h ON j.run_id=h.run_id AND j.criterion=h.criterion "
        "WHERE j.scored_by='judge' AND h.scored_by='human'").fetchall()
    if len(pairs) >= 8:
        agree = sum(1 for p in pairs if p["js"] == p["hs"]) / len(pairs)
        lines.append(f"judge-人工一致率: {agree:.0%} (样本{len(pairs)})")
    else:
        lines.append(f"judge-人工一致率: 样本不足(<8, 当前{len(pairs)}), 不下结论")
    lines.append("== 成本(收割制) ==")
    for r in conn.execute(
            "SELECT provider, cost_currency, SUM(prompt_tokens) p, "
            "SUM(completion_tokens) c, COUNT(*) n FROM model_calls "
            "GROUP BY provider, cost_currency").fetchall():
        lines.append(f"{r['provider']}: {r['n']}次记账 in{r['p']}/out{r['c']} tokens ({r['cost_currency']})")
    lines.append("== 门禁 ==")
    for r in conn.execute(
            "SELECT result, COUNT(*) n FROM verifier_checks GROUP BY result").fetchall():
        lines.append(f"{r['result']}: {r['n']}")
    return "\n".join(lines)


class _Proc:
    """子进程结果（含 stderr 摘要，便于失败时把根因写进台账）。"""

    def __init__(self, returncode, stdout=None, stderr=None):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


async def _exec(cmd):
    """跑命令并捕获 stderr——12-13 周报失败只记到 exit 1，根因丢在 hermes stderr 里。"""
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    return _Proc(proc.returncode, out, err)


def _run_sync(cmd):
    """与 health._run 同约定：(rc, stdout, stderr)，便于告警出口复用同一个 runner。"""
    import subprocess
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=45,
                       errors="replace")
    return p.returncode, p.stdout, p.stderr


def _err_summary(err, maxlen=200):
    """取 stderr 最后一行有效内容（滤掉 [hermes-otel] 噪声与空行）。"""
    if not err:
        return ""
    if isinstance(err, (bytes, bytearray)):
        err = err.decode("utf-8", "replace")
    lines = [ln.strip() for ln in err.splitlines()
             if ln.strip() and not ln.startswith("[hermes-otel]")]
    return (lines[-1] if lines else "")[:maxlen]


def push_weixin(opts, text, runner=None):
    """同步微信推送（L5 告警的降级通道）。

    为何需要同步版：告警由 `alerting.send()` 统一发出，它跑在作业的
    `asyncio.to_thread` 里，且要与 `health.notify_feishu` 共用 runner 约定。
    `push_weekly` 是 async 且只服务周报本身，不能复用。

    注意：本通道经 claw SSH，claw 宕机时必然失败——所以它只是降级，
    首选通道是 dev 本机飞书（规约 22：告警不依赖被监控对象）。
    """
    import subprocess  # noqa: F401  (runner 默认实现用)
    runner = runner or _run_sync
    remote = "/root/.local/bin/hermes send --to weixin " + shlex.quote(text)
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
           opts.get("claw_ssh", "root@claw.sunrong.site"), remote]
    rc, out, err = runner(cmd)
    if rc:
        detail = _err_summary(err)
        raise RuntimeError("weixin push failed: exit %s: %s"
                           % (rc, detail or "(no stderr)"))
    return True


async def training_section(executor=None, game_ssh="root@game.sunrong.site"):
    """周报训练段：只读 game 的 coach-state.json。失败降级为可见提示，不阻断周报。"""
    executor = executor or _exec
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", game_ssh,
           "cat /root/repos/resume/interview-prep/coach-state.json"]
    proc = await executor(cmd)
    if getattr(proc, "returncode", 1):
        return "训练状态不可读（game 离线或文件缺失）"
    try:
        st = json.loads(getattr(proc, "stdout", "") or "")
    except (ValueError, TypeError):
        return "训练状态解析失败"
    ls = st.get("last_session") or {}
    wk = st.get("weekly_target") or {}
    lines = [f"累计{st.get('sessions_total', 0)}场 | 周目标{wk.get('fragment', 3)}碎片+{wk.get('full_mock', 1)}全真"]
    if ls:
        lines.append(f"最近: {ls.get('date', '')} {ls.get('mode', '')} 评分{ls.get('scores', '')}")
    wq = st.get("weak_queue") or []
    if wq:
        lines.append("弱项队列: " + "；".join(wq[:3]))
    return "\n".join(lines)


async def push_weekly(conn, opts, executor=None):
    """周报推个人微信：经 claw Hermes 的 weixin home channel。

    OpenClaw 企微链路已随其停用失效，改用 hermes send --to weixin。
    失败必须可见：hermes send 退出码非 0 时抛错（带 stderr 摘要），
    由 service._tracked 记进 scheduler_job_runs/scheduler_job_state。
    """
    executor = executor or _exec
    text = weekly_report(conn)[:600]
    try:
        training = await training_section(
            executor, opts.get("game_ssh", "root@game.sunrong.site"))
    except Exception as e:  # 训练段失败不阻断周报，但必须可见
        training = f"训练段异常: {e}"
    full = text + "\n== 面试训练 ==\n" + training
    remote = "/root/.local/bin/hermes send --to weixin " + shlex.quote(full)
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
           opts.get("claw_ssh", "root@claw.sunrong.site"), remote]
    proc = await executor(cmd)
    rc = getattr(proc, "returncode", 0)
    if rc:
        detail = _err_summary(getattr(proc, "stderr", None))
        raise RuntimeError("weekly report push failed: hermes send exit %s%s"
                           % (rc, (": " + detail) if detail else ""))
    return full
