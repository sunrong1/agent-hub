"""MCP 调用方身份：token→agent 映射、身份头核对、当前 agent 传递。

背景：dev / claw 两个 Hermes 实例共用同一个 MCP 端点写入同一套数据，
      若不带身份，hub 无法把一次写入归因到某个 agent，审计形同虚设。
机制：Authorization: Bearer <agent-token>  →  映射出 agent
      X-Hermes-Profile: <agent>            →  与 token 映射结果交叉核对
模式：HUB_MCP_AUTH_MODE=observe（默认，只告警不拦）| enforce（缺身份即拒写）
"""
from __future__ import annotations

import os
from contextvars import ContextVar

AGENT_HEADER = "X-Hermes-Profile"
AGENTS = ("dev", "claw")

_current_agent: ContextVar[str | None] = ContextVar("hub_current_agent", default=None)


def token_to_agent() -> dict[str, str]:
    """token -> agent 映射；token 只存在于 .env，不进代码库。"""
    out: dict[str, str] = {}
    for agent in AGENTS:
        tok = (os.environ.get(f"HUB_TOKEN_{agent.upper()}") or "").strip()
        if tok:
            out[tok] = agent
    return out


def resolve(authorization: str | None, identity: str | None) -> tuple[str | None, str]:
    """返回 (agent, reason)。agent 为 None 表示未解析出身份。"""
    if not authorization:
        return None, "missing_authorization"
    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None, "not_bearer"
    agent = token_to_agent().get(parts[1].strip())
    if not agent:
        return None, "unknown_token"
    if identity and identity.strip() != agent:
        return None, f"identity_mismatch:{identity.strip()}"
    return agent, "ok"


def current_agent() -> str:
    """当前请求的 agent 身份；解析不出时返回 unknown（不会静默当成某个 agent）。"""
    return _current_agent.get() or "unknown"


def set_current_agent(agent: str | None):
    return _current_agent.set(agent)


def reset_current_agent(token) -> None:
    """请求结束必须 reset：SSE/流式长连接复用任务上下文，不 reset 会身份串号。"""
    _current_agent.reset(token)


def record_denial(conn, target: str, ref: str, layer: str, reason: str,
                  result: str = "denied") -> None:
    # 被拒绝(或 observe 模式标记)的写入尝试必须进审计表。
    # 只落在 journal 里等于查不到 —— 越权尝试恰恰是最需要被查到的。
    try:
        import json, logging
        conn.execute(
            "INSERT INTO verifier_checks(target,ref,layer,result,hits_json,agent_id) "
            "VALUES(?,?,?,?,?,?)",
            (target, ref, layer, result,
             json.dumps([{"rule": layer, "reason": (reason or "")[:200]}], ensure_ascii=False),
             current_agent()))
        conn.commit()
    except Exception:
        import logging
        logging.getLogger("hub.identity").exception("record_denial failed")


def auth_mode() -> str:
    return (os.environ.get("HUB_MCP_AUTH_MODE") or "observe").strip().lower()


def gate_write(agent_id: str | None) -> dict | None:
    """写入门禁：返回 None 表示放行；否则返回给 Agent 看的错误结构。"""
    if auth_mode() != "enforce":
        return None
    if agent_id and agent_id != "unknown":
        return None
    return {
        "ok": False,
        "error": (
            "unauthorized: 缺少可识别的调用方身份。请在 MCP 客户端配置 "
            "Authorization: Bearer <agent-token> 与 " + AGENT_HEADER + ": <agent>。"
        ),
        "agent_id": agent_id or "unknown",
    }


def gate_read(agent_id: str | None) -> dict | None:
    """读门禁：敏感只读工具（成本账本等）在 enforce 模式下同样要求可识别身份。"""
    if auth_mode() != "enforce":
        return None
    if agent_id and agent_id != "unknown":
        return None
    return {
        "ok": False,
        "error": (
            "unauthorized: 敏感读取需要可识别的调用方身份。请在 MCP 客户端配置 "
            "Authorization: Bearer <agent-token> 与 " + AGENT_HEADER + ": <agent>。"
        ),
        "agent_id": agent_id or "unknown",
    }
