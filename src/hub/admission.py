"""L1 准入层：唯一的 Enforcement Chain 实现点。

改造前的病灶（2026-12-14 审计）：
  identity.gate_write / capability.check / record_denial 三道门禁，由 mcp_face.py
  里 13 个 MCP 工具**各自手写串联**（每个工具重复 8~12 行）。顺序靠人工记忆：
  必须先 identity、再 capability、最后才是下游内容校验。新增一个工具漏掉一步，
  就是一个权限洞，而且没有任何测试会红。
  EGP §4.5「不允许 Agent 绕过 Hub 的授权边界」在改造前只是**纪律**，不是**结构**。

改造后：链只写一次，工具只声明「我是什么能力」（`CAPABILITIES` 表），
准入由 `admit()` 统一执行。忘记声明由 `tests/test_arch.py` 静态断言拦下。

链序（结构固定，不可调换）：
  1 identity    身份可识别性   enforce 拒 / observe 放行
  2 capability  域授权         enforce 拒 / observe 标 flagged
  3 audit       拒绝与标记一律落 verifier_checks（只进 journal 等于查不到）

内容级 verifier（口径/敏感词/路径穿越）留在各能力模块内部执行，
由 Spec.content_checked 声明 + arch test 校验「声明了就必须真的调到」。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from hub import capability, identity

log = logging.getLogger("hub.admission")

WRITE = "write"
READ = "read"


@dataclass(frozen=True)
class Spec:
    """一条能力的准入声明。

    target        审计表 verifier_checks.target 的取值（vault|blog|plans|...）
    access        WRITE 走 gate_write，READ 走 gate_read
    domain        固定 capability 域；None 表示不受域授权约束
    domain_arg    动态域：域值来自工具入参（如 vault_write 的 domain 参数）
    content_checked  该能力的内容是否在下游过 verifier（arch test 据此断言）
    """
    target: str
    access: str = WRITE
    domain: str | None = None
    domain_arg: str | None = None
    content_checked: bool = False


# 能力注册表：MCP 工具名的唯一准入事实源。
# 新增 MCP 工具必须在此登记，否则 tests/test_arch.py 红。
CAPABILITIES: dict[str, Spec] = {
    # ---- 写：知识库 / 公开博客（内容过 verifier） ----
    "vault_write": Spec("vault", WRITE, domain_arg="domain", content_checked=True),
    "blog_write": Spec("blog", WRITE, domain=capability.PUBLIC_DOMAIN, content_checked=True),
    # ---- 写：计划与提案 ----
    "plan_save": Spec("plans", WRITE, domain=capability.PLANS_DOMAIN),
    "plan_approve": Spec("plans", WRITE),
    "proposal_decide": Spec("proposals", WRITE),
    "proposal_submit": Spec("proposals", WRITE),
    # ---- 写：公司工作日志（用户亲报数据，身份可信即放行，不做域检查） ----
    "worklog_write": Spec("worklog", WRITE),
    # ---- 读：敏感（成本账本 / 熵报告 / 计划 / 日志 / 提案台账 / 资产审计） ----
    "cost_query": Spec("cost", READ),
    "entropy_report": Spec("entropy", READ),
    "plan_get": Spec("plans", READ),
    "plan_template": Spec("plans", READ),
    "proposal_list": Spec("proposals", READ),
    "worklog_get": Spec("worklog", READ),
    "asset_audit": Spec("audit", READ),
}


def admit(conn, spec: Spec, ref: str, *, domain: str | None = None) -> dict | None:
    """执行准入链。

    返回 None 表示放行；否则返回可直接回给 Agent 的拒绝结构（含 agent_id）。
    domain 显式传入时优先于 spec.domain（vault_write 这类域随入参变化的能力）。
    """
    agent = identity.current_agent()

    # ---- 1. identity ----
    gate = identity.gate_write(agent) if spec.access == WRITE else identity.gate_read(agent)
    if gate is not None:
        identity.record_denial(conn, spec.target, ref, "identity", gate.get("error", ""))
        return gate

    # ---- 2. capability ----
    use_domain = domain if domain is not None else spec.domain
    if use_domain is not None:
        allowed, reason = capability.check(conn, agent, use_domain,
                                           write=(spec.access == WRITE))
        if not allowed:
            identity.record_denial(conn, spec.target, ref, "capability", reason)
            return {"ok": False, "error": "capability_denied: %s" % reason,
                    "agent_id": agent}
        if reason != "ok":
            # observe 模式：放行但留痕。越权尝试必须查得到（EGP L3 审计职责）。
            identity.record_denial(conn, spec.target, ref, "capability", reason,
                                   result="flagged")
    return None


def admit_tool(conn, name: str, ref: str, *, domain: str | None = None) -> dict | None:
    """按注册表名字准入。未登记的能力名直接拒绝（fail-closed，不放行未知）。"""
    spec = CAPABILITIES.get(name)
    if spec is None:
        log.error("admission: 未登记的能力 %s 被调用，按拒绝处理", name)
        return {"ok": False, "error": "unauthorized: capability_not_registered:%s" % name,
                "agent_id": identity.current_agent()}
    return admit(conn, spec, ref, domain=domain)
