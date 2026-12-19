"""按调用方 agent 分级写域（capability）。

模型：capability[agent] = {read: [域...], write: [域...]}
配置：kv_config['capability']（JSON），缺省用 DEFAULT_CAPABILITY
模式：HUB_CAPABILITY_MODE=observe（只落审计不拦，默认）| enforce（越域拒绝）

域：
  job / work / family / reading / life / infra  → vault 目录域
  public → 公开博客（blog_write）
  plans → 计划草案（plan_save）
"""
from __future__ import annotations

import json
import logging
import os

log = logging.getLogger("hub.capability")

VAULT_DOMAINS = ("job", "work", "family", "reading", "life", "infra")
PUBLIC_DOMAIN = "public"
PLANS_DOMAIN = "plans"
ALL_DOMAINS = VAULT_DOMAINS + (PUBLIC_DOMAIN, PLANS_DOMAIN)

# dev 是用户交互面：写全部域；claw 是执行/定时面：只写生活与运维域，
# 且不碰公开博客与求职域（简历/项目由人主导）。
DEFAULT_CAPABILITY = {
    "dev": {
        "read": list(VAULT_DOMAINS) + [PUBLIC_DOMAIN, PLANS_DOMAIN],
        "write": list(VAULT_DOMAINS) + [PUBLIC_DOMAIN, PLANS_DOMAIN],
    },
    "claw": {
        "read": list(VAULT_DOMAINS) + [PLANS_DOMAIN],
        "write": ["life", "infra", PLANS_DOMAIN],
    },
}


def mode() -> str:
    return (os.environ.get("HUB_CAPABILITY_MODE") or "observe").strip().lower()


def load(conn) -> dict:
    """从 kv_config 读 capability；没有就用默认。配置坏了也退回默认，不静默放权。"""
    try:
        row = conn.execute("SELECT value FROM kv_config WHERE key='capability'").fetchone()
        raw = row["value"] if row else None
        if raw:
            data = json.loads(raw)
            if isinstance(data, dict) and data:
                return data
    except Exception:
        # 12-14（L5）：原为静默 pass。退回 DEFAULT_CAPABILITY 方向是安全的
        # （默认比自定义更严格），但**必须留痕**：否则用户手改了 kv_config.capability
        # 却因 JSON 语法错误静默不生效，配置与实际权限长期背离而无从察觉。
        log.warning("capability 配置解析失败，退回 DEFAULT_CAPABILITY", exc_info=True)
    return DEFAULT_CAPABILITY


def ensure_seed(conn) -> None:
    """首次启动把默认 capability 写进 kv_config，便于以后直接在库里改。"""
    try:
        row = conn.execute("SELECT value FROM kv_config WHERE key='capability'").fetchone()
        if row:
            return
        conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('capability',?)",
                     (json.dumps(DEFAULT_CAPABILITY, ensure_ascii=False),))
        conn.commit()
    except Exception:
        # 播种失败不影响本次启动（load 会退回默认），但意味着「改库即改权限」
        # 这条运维路径没建起来，下次启动会重试。留痕便于发现库只读/写锁等问题。
        log.warning("capability 播种失败（下次启动重试）", exc_info=True)


def check(conn, agent_id: str | None, domain: str, *, write: bool = True) -> tuple[bool, str]:
    """返回 (allowed, reason)。observe 模式一律 allowed，只带 reason 供审计。"""
    reason = ""
    agent = (agent_id or "unknown").strip()
    cap = load(conn).get(agent)
    if cap is None:
        reason = f"no_capability_for_agent:{agent}"
    else:
        allowed_domains = cap.get("write" if write else "read", []) or []
        if domain not in allowed_domains:
            reason = f"domain_not_granted:{domain}"
        else:
            reason = "ok"
    allowed = reason == "ok"
    if not allowed and mode() != "enforce":
        return True, reason          # observe：只记审计
    return allowed, reason