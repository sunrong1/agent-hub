"""2026-12-10 重启卡死 90s 修复的回归测试。

实测链路：SIGTERM → uvicorn "Waiting for connections to close" → MCP SSE 长连接
(GET /mcp/) 永不结束 → 耗满 systemd TimeoutStopSec(90s) → SIGKILL。
修法：uvicorn timeout_graceful_shutdown=10 + systemd TimeoutStopSec=30 双保险。
"""
import inspect
from pathlib import Path


def test_uvicorn_bounds_graceful_shutdown():
    """uvicorn 必须设优雅关闭上限：MCP SSE 长连接不会自己结束。"""
    from hub import main
    src = inspect.getsource(main)
    assert "timeout_graceful_shutdown" in src, \
        "uvicorn.run 未设 timeout_graceful_shutdown → 重启必然卡满 systemd 超时"


def test_uvicorn_graceful_shutdown_is_bounded():
    """上限必须是个小数字（秒级），不能是 None/超大值。"""
    from hub import main
    src = inspect.getsource(main)
    for line in src.split("\n"):
        if "timeout_graceful_shutdown" in line and "=" in line:
            value = line.split("=")[1].strip().rstrip(")")
            assert value.isdigit() and int(value) <= 30, \
                "graceful shutdown 上限应为 <=30 的秒数, got: %s" % value
            return
    raise AssertionError("找不到 timeout_graceful_shutdown 的赋值行")


def test_systemd_unit_has_stop_timeout():
    """systemd 单元必须有显式 TimeoutStopSec，与 uvicorn 上限匹配。"""
    unit = Path(__file__).resolve().parent.parent / "deploy" / "systemd" / "hub.service"
    text = unit.read_text()
    assert "TimeoutStopSec=" in text, \
        "hub.service 缺 TimeoutStopSec → 默认 90s 太长，重启拖半分钟以上"
