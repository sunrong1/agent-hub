import logging
import os

import uvicorn

from hub.app import create_app


def build_app():
    return create_app(
        db_path=os.environ.get("HUB_DB", "/opt/hub/hub.db"),
        internal_token=os.environ["HUB_INTERNAL_TOKEN"],
        console_token=os.environ.get("HUB_CONSOLE_TOKEN", ""),
        statedb_path=os.environ.get("HERMES_STATEDB", "/root/.hermes/state.db"),
        hermes_cli=os.environ.get("HERMES_CLI", "/root/.local/bin/hermes"),
        hermes_config=os.environ.get("HERMES_CONFIG", "/root/.hermes/config.yaml"),
        claw_ssh=os.environ.get("CLAW_SSH", "root@claw.sunrong.site"),
        claw_statedb_path=os.environ.get("CLAW_STATEDB", "/root/.hermes/state.db"),
        claw_harvest=os.environ.get("CLAW_HARVEST", "1") == "1",
        job_timeout_sec=int(os.environ.get("JOB_TIMEOUT_SEC", "300")),
        job_alert_after_failures=int(os.environ.get("JOB_ALERT_AFTER", "2")),
        enable_mcp=os.environ.get("ENABLE_MCP") == "1",
        # 生产必须显式打开：service.py 里 nightly_catchup 默认已改为 False
        # （防止 pytest / 脚本环境真的 spawn hermes CLI）。
        nightly_catchup=os.environ.get("NIGHTLY_CATCHUP", "1") == "1",
        minimax_api_key=os.environ.get("MINIMAX_API_KEY", ""),
        minimax_base_url=os.environ.get("MINIMAX_BASE_URL", "https://api.minimaxi.com/v1"),
        minimax_model=os.environ.get("MINIMAX_MODEL", "MiniMax-M3.1-Flash"),
        # 成本护栏（12-09）：默认开熔断 —— 超阈值时清理 PPID==1 的 hermes_kernel_runner 孤儿，
        # 避免「单个 oneshot 无限重试」把整月 Token Plan 烧光（12-08/09 实测单日 8700 万 cache_read）。
        cost_guard_minutes=int(os.environ.get("COST_GUARD_MINUTES", "15")),
        cost_guard_max_rows=int(os.environ.get("COST_GUARD_MAX_ROWS", "8")),
        cost_guard_max_cache_read=int(os.environ.get("COST_GUARD_MAX_CACHE_READ", "5000000")),
        cost_guard_cooldown_s=int(os.environ.get("COST_GUARD_COOLDOWN_S", "3600")),
        cost_guard_kill_orphans=os.environ.get("COST_GUARD_KILL_ORPHANS", "1") == "1",
        # 反思专属模型（12-18）：dev config default 改为 qwen4-max 后，反思显式走 M4
        reflect_model=os.environ.get("REFLECT_MODEL", "MiniMax-M4"),
        reflect_provider=os.environ.get("REFLECT_PROVIDER", "minimax-cn"),
    )


if __name__ == "__main__":
    # 作业日志默认被 root logger 的 WARNING 吞掉；抬到 INFO 才能在 journald 看到收割/判分/反思
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
        # 2026-12-10 实测：MCP streamable-HTTP 的 GET /mcp/ 是 SSE 长连接，永不自然结束，
    # uvicorn 默认"等现有连接关闭"→ 重启必卡满 systemd TimeoutStopSec(90s) 被 SIGKILL。
    # 给优雅关闭设上限：SIGTERM 后在途请求最多等 10s，随后强制断开残留连接。
    uvicorn.run(build_app(), host="127.0.0.1", port=int(os.environ.get("HUB_PORT", "8010")),
                timeout_graceful_shutdown=10)
