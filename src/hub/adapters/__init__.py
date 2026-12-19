import asyncio
import os
import signal
import time
from dataclasses import dataclass
from typing import Optional, Protocol


@dataclass
class AgentResult:
    status: str
    answer: Optional[str] = None
    latency_ms: int = 0
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    model: Optional[str] = None
    raw: str = ""


class AgentAdapter(Protocol):
    name: str

    async def run(self, task: str, *, model: Optional[str] = None,
                  timeout_s: int = 180, session: Optional[str] = None) -> AgentResult: ...


def _kill_marker(marker):
    """补刀：killpg 打不到自己 setsid 的后代（如 hermes 的 kernel runner）。

    12-09 实测：setsid 子进程的 pgid/sid 都等于它自己，父进程 killpg 完全打不到。
    所以 spawn 时注入唯一 HUB_CLI_MARKER，这里按 /proc/*/environ 精确匹配后 SIGKILL。
    用环境变量而不是按 cmdline 扫，是为了不误杀 gateway 自己的 kernel runner。
    """
    if not marker:
        return 0
    needle = ("HUB_CLI_MARKER=" + marker).encode()
    killed = 0
    try:
        names = os.listdir("/proc")
    except OSError:
        return 0
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/environ" % name, "rb") as f:
                if needle not in f.read():
                    continue
            os.kill(int(name), signal.SIGKILL)
            killed += 1
        except (OSError, PermissionError, ValueError):
            continue
    return killed


async def _kill_tree(proc, marker=None):
    """杀掉整个进程组 + 按 marker 补刀 setsid 后代。

    12-09 实测：/root/.local/bin/hermes 是 wrapper，真正干活的 python3 是它的子进程。
    只 proc.kill() 掉 wrapper → 子进程变孤儿继续跑：作业在 07:52:52 报了 timeout，
    孤儿进程却在 07:55:06 才把计划落库（晚了 2 分 14 秒）→ 「计划晚于作业结束」，
    下游按固定时刻定稿发布就会发布上一版。start_new_session + killpg 才能连锅端。
    killpg 仍打不到自己 setsid 的后代，交给 _kill_marker 按环境变量补刀。
    """
    try:
        pgid = os.getpgid(proc.pid)
    except (ProcessLookupError, PermissionError, OSError):
        pgid = None
    try:
        if pgid is not None:
            os.killpg(pgid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        pass
    _kill_marker(marker)
    try:
        await proc.wait()
    except ProcessLookupError:
        pass


async def _exec(cmd, timeout_s, marker=None):
    t0 = time.monotonic()
    env = dict(os.environ)
    if marker:
        env["HUB_CLI_MARKER"] = marker
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True, env=env)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout_s)
    except asyncio.TimeoutError:
        await _kill_tree(proc, marker)
        return None, None, int((time.monotonic() - t0) * 1000), "timeout"
    except asyncio.CancelledError:
        # 上层取消（计划一落地就取消 CLI）→ 同样要连锅端，否则留下孤儿继续写库
        await _kill_tree(proc, marker)
        raise
    ms = int((time.monotonic() - t0) * 1000)
    status = "ok" if proc.returncode == 0 else "error"
    return out.decode(errors="replace"), err.decode(errors="replace"), ms, status
