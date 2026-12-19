"""MCP 工具面：给选手 Agent 调用。

准入（身份 / 域授权 / 审计）统一走 `admission.admit_tool`，本文件不再手写门禁链。
能力声明见 `admission.CAPABILITIES`——新增工具必须在那里登记，否则 arch test 红。
内容级确定性校验（口径 / 敏感词 / 路径穿越）在各能力模块内部执行。
"""
import json
import logging

from mcp.server.mcpserver import MCPServer

from hub import admission, audit, blog, entropy, identity, plans, proposals, vault, worklog

log = logging.getLogger("hub.mcp_face")


def build_mcp(conn, opts):
    mcp = MCPServer("hub")

    @mcp.tool()
    async def vault_write(domain: str, title: str, content: str) -> dict:
        """写入知识库。domain 限 job|work|family|reading|life|infra；内容过口径门禁。"""
        gate = admission.admit_tool(conn, "vault_write", f"{domain}/{title}", domain=domain)
        if gate:
            return gate
        return await vault.vault_write(
            conn, domain, title, content,
            agent_id=identity.current_agent(),
            ssh_host=opts.get("vault_ssh", "root@game.sunrong.site"))

    @mcp.tool()
    async def blog_write(title: str, content: str, category: str = "dev") -> dict:
        """写公开博客。内容先过六类敏感词门禁（雇主/公司名/求职词/版本号/时间数字/个人项目），命中即拒。frontmatter 需按博客规范自带。"""
        gate = admission.admit_tool(conn, "blog_write", title)
        if gate:
            return gate
        return await blog.blog_write(conn, title, content, category=category,
                                     agent_id=identity.current_agent(),
                                     ssh_host=opts.get("vault_ssh", "root@game.sunrong.site"))

    @mcp.tool()
    async def plan_save(plan_date: str, draft_json: str, generated_by: str = "") -> dict:
        """保存明日计划草案。fixed_blocks 必须与配置原样一致；22:30 后不排任务。"""
        gate = admission.admit_tool(conn, "plan_save", plan_date)
        if gate:
            return gate
        try:
            return plans.save_plan(conn, plan_date, json.loads(draft_json),
                                   generated_by or None,
                                   agent_id=identity.current_agent())
        except (ValueError, json.JSONDecodeError) as e:
            return {"ok": False, "error": str(e)}

    @mcp.tool()
    async def plan_approve(plan_date: str) -> dict:
        """批准计划；摘要写入 claw 供次日 07:30 提醒引用。"""
        # 批准是高权写操作，enforce 模式下拒绝不可识别身份
        gate = admission.admit_tool(conn, "plan_approve", plan_date)
        if gate:
            return gate
        try:
            r = plans.approve_plan(conn, plan_date)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        # L4：写 claw 摘要收敛到投影唯一出口（原为在此手拼 ssh printf，与
        # plans.approve_and_push 各写一遍；且旧写法不校验目标内容，写坏了也 exit=0）。
        # 内容由权威源（approved_json）重渲染，和 06:30 巡检 / rebuild 同一条路径。
        from hub import projections
        pr = await projections.push(conn, "claw_today_plan", opts=opts,
                                    plan_date=plan_date)
        pushed = bool(pr.get("ok")) and not pr.get("skipped")
        push_error = pr.get("error")
        if not pushed:
            log.error("plan_approve push failed date=%s err=%s", plan_date, push_error)
        out = dict(r)
        out["pushed"] = pushed
        out["push_error"] = push_error
        return out

    @mcp.tool()
    async def cost_query(period: str = "") -> dict:
        """按 provider 查询成本账本（收割制）。

        12-08 补：claw 数据纳入采集后，dev 与 claw 同为 minimax-cn，
        只按 provider 分组会把两边混在一起、看不到 cache_read 这类大头。
        因此同时给出按 agent 的拆分。
        """
        # 成本账本是敏感读，enforce 模式下拒绝不可识别身份
        gate = admission.admit_tool(conn, "cost_query", "query")
        if gate:
            return gate
        rows = conn.execute(
            "SELECT provider, cost_currency, SUM(prompt_tokens) AS prompt_tokens, "
            "SUM(completion_tokens) AS completion_tokens, COUNT(*) AS calls "
            "FROM model_calls GROUP BY provider, cost_currency").fetchall()
        by_agent = conn.execute(
            "SELECT agent, COUNT(*) AS calls, SUM(prompt_tokens) AS prompt_tokens, "
            "SUM(completion_tokens) AS completion_tokens, "
            "SUM(cache_read_tokens) AS cache_read_tokens, "
            "SUM(reasoning_tokens) AS reasoning_tokens "
            "FROM model_calls GROUP BY agent").fetchall()
        return {"by_provider": [dict(r) for r in rows],
                "by_agent": [dict(r) for r in by_agent]}

    @mcp.tool()
    async def asset_audit(days: int = 30) -> dict:
        """月环资产审计（只读）：hub.db 证据存量 + 三仓库提交增量。不推送。"""
        gate = admission.admit_tool(conn, "asset_audit", "days:%d" % days)
        if gate:
            return gate
        return await audit.asset_audit(conn, opts, days=days)

    @mcp.tool()
    async def entropy_report(days: int = 7, weeks: int = 4) -> dict:
        """熵审计报告（只读）：当前熵指标（E_net/台账/失败率/积压）+ 按周趋势。

        过读门禁：enforce 模式下拒绝不可识别身份。
        """
        gate = admission.admit_tool(conn, "entropy_report", "report")
        if gate:
            return gate
        return {"current": entropy.entropy_stats(conn, days=max(1, min(days, 90))),
                "trend": entropy.entropy_trend(conn, weeks=max(1, min(weeks, 26)))}

    @mcp.tool()
    async def proposal_list(period: str = "", status: str = "") -> dict:
        """列出反思提案（待批准/已决）。period/status 可选过滤。"""
        gate = admission.admit_tool(conn, "proposal_list", period or status or "all")
        if gate:
            return gate
        return proposals.list_proposals(conn, period=period or None, status=status or None)

    @mcp.tool()
    async def proposal_decide(period: str, proposal_id: str, decision: str,
                              note: str = "") -> dict:
        """批准/否决一条反思提案（decision: approved/rejected），写时间戳台账。"""
        # 提案决策是写操作，与 plan_approve 同级门禁
        gate = admission.admit_tool(conn, "proposal_decide", f"{period}/{proposal_id}")
        if gate:
            return gate
        try:
            return {"ok": True, **proposals.decide_proposal(
                conn, period, proposal_id, decision, note)}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    @mcp.tool()
    async def plan_get(plan_date: str = "", limit: int = 3) -> dict:
        """读计划草案/已批记录：plan_date 指定则查单日，否则返回最近 limit 条（≤10）。
        敏感读：过 gate_read；每条附 draft（draft_json 反序列化，失败时仅回原文）。"""
        gate = admission.admit_tool(conn, "plan_get", plan_date or "recent:%d" % limit)
        if gate:
            return gate
        out = []
        for r in plans.get_plan(conn, plan_date, limit):
            try:
                r["draft"] = json.loads(r.get("draft_json") or "{}")
            except (ValueError, json.JSONDecodeError):
                pass
            out.append(r)
        return {"plans": out}

    @mcp.tool()
    async def plan_template() -> dict:
        """读 kv_config 的 fixed_blocks 原文 + 排期约束（tasks 键名 / 22:30 上限）——
        plan_save 前先取此值原样复制，终结「必须原样一致」靠猜。敏感读：过 gate_read。"""
        gate = admission.admit_tool(conn, "plan_template", "template")
        if gate:
            return gate
        return plans.plan_template(conn)

    @mcp.tool()
    async def worklog_write(log_date: str, raw_text: str) -> dict:
        """写入公司工作日志（时间块记录，markdown 表格或自由文本）。UPSERT 同日覆盖。
        过写门禁；不做 capability domain 检查——公司记录是用户亲报数据，身份可信即放行。"""
        gate = admission.admit_tool(conn, "worklog_write", log_date)
        if gate:
            return gate
        try:
            return worklog.save_worklog(conn, log_date, raw_text)
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    @mcp.tool()
    async def proposal_submit(text: str, period: str = "") -> dict:
        """教练/反思增量提交一条改进提案（pending，待用户批准后才生效）。过写门禁。
        period 缺省为 daily:<今日 Asia/Shanghai>。同 text 去重，不覆盖已决定提案。"""
        from datetime import datetime, timezone, timedelta
        per = period or "daily:" + datetime.now(
            timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        gate = admission.admit_tool(conn, "proposal_submit", per)
        if gate:
            return gate
        if not text.strip():
            return {"ok": False, "error": "empty proposal text"}
        item = proposals.append_proposal(conn, per, text.strip(), source="coach")
        return {"ok": True, "period": per, "proposal": item}

    @mcp.tool()
    async def worklog_get(log_date: str = "") -> dict:
        """读公司工作日志：指定日期或最近一条。敏感读：过 gate_read。"""
        gate = admission.admit_tool(conn, "worklog_get", log_date or "latest")
        if gate:
            return gate
        r = (worklog.get_worklog(conn, log_date) if log_date
             else worklog.get_latest(conn))
        return {"worklog": r} if r else {"worklog": None, "note": "窗口内无记录"}

    return mcp
