"""L3 执行层：作业描述符与实现。

改造前的病灶（2026-12-14 审计）：
  12 个作业以闭包形式硬编码在 service.py 的 build_scheduler() 里（342 行），
  调度参数、超时、告警、业务逻辑、内联 SQL 全混在一个函数内。
  后果：作业不可单测（只能整体测 scheduler）、不可单独启停、
  misfire_grace_time 语义散落 12 处、加作业必须改 service.py。

改造后职责分离：
  · `JobSpec`   描述「怎么调度」——id / trigger / timeout / enabled
  · `handler`   描述「做什么」——async def(ctx) -> Any，只碰业务，不碰调度
  · `service.py` 只做装配 + `_tracked` 统一包装（台账 / 超时 / 连续失败告警）

线程约定（勿改）：作业里的 DB 写入要么在事件循环线程（用 ctx.conn），
要么在作业内自开连接（ctx.open_conn()）——sqlite3 连接有线程亲和性，
12-08 收割作业踩过这个坑。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

log = logging.getLogger("hub.jobs")

CST = timezone(timedelta(hours=8))

# 12-18（用户指令：最长超时 600s）：外层硬预算 600s。
# 工具面收敛到 `-t hub` 后 nightly_plan 实测 78.2s / 1 次 API / 0 次工具调用
# （改前 344~954s、落库前 18~55 轮环境探索），600s 有 7.7 倍余量。
# 必须**严格大于**内层 nightly_timeout_s 默认 540s —— 外层先杀内层是 12-08
# ('timeout after 300s') 与 12-17 (duration_ms=300013) 两次故障的同一形态。
NIGHTLY_TIMEOUT = 600
# 12-18（用户指令：最长超时 600s）：反思类作业的外层硬预算。
# 必须**严格大于** reflector 内层上限（540s）——12-17 的故障正是外层 300s
# 先杀内层 600s，reflect_timeout_s 从未生效（duration_ms=300013 精确卡线）。
# 留出的 60s 余量用于：落 reflections 表 + 写提案台账 + 推飞书。
REFLECT_TIMEOUT = 600


@dataclass
class JobContext:
    """作业运行上下文。conn 属于事件循环线程，threadpool 作业须用 open_conn()。"""
    conn: Any
    opts: dict
    db_path: str = ""
    statedb_path: str = ""

    def open_conn(self):
        """为 threadpool 作业开一条新连接（None 表示内存库，退回共享 conn）。"""
        if not self.db_path:
            return None
        from hub import db as hubdb
        return hubdb.connect(self.db_path)

    def opt(self, key, default=None):
        return (self.opts or {}).get(key, default)


@dataclass(frozen=True)
class JobSpec:
    """一条作业的调度声明。

    id        APScheduler job id，也是台账 scheduler_job_state.job_id
    trigger   {"type":"interval","minutes":15} | {"type":"cron","hour":22,"minute":0}
              | {"type":"date","run_now":True}
    handler   async def(ctx: JobContext) -> Any
    timeout   单作业外层超时（秒）；None 用全局默认
    enabled   可选：注册期开关，返回 False 则不注册（区别于 handler 内部自跳过）
    misfire   补跑窗口；周期作业必须 >= 3600，否则进程重启即丢任务
    severity  告警口径："critical" 首次失败即告警 / "normal" 连续 N 次 / None 按
              trigger 自动推导（cron 与 date → critical，interval → normal）。
              依据：`alert_after=2` 对周作业等于「两周后才告警」——12-14 周报
              失败一次就静默，正是这个口径错配。低频作业不存在「等第二次」的意义。
    stale_after_minutes  多久没成功算「作业根本没在跑」，由 watchdog 巡检。
              显式声明而非从 trigger 推算：cron 周期语义（daily/weekly/hourly）
              靠猜容易错，且新作业加进来时默认值必须是保守的（None = 不检查）。
    """
    id: str
    trigger: dict
    handler: Callable[[JobContext], Awaitable[Any]]
    timeout: int | None = None
    enabled: Callable[[dict], bool] | None = None
    misfire: int = 3600
    severity: str | None = None
    stale_after_minutes: int | None = None

    @property
    def alert_severity(self) -> str:
        """未显式声明时按触发类型推导：低频作业不允许「等第二次失败」。"""
        if self.severity:
            return self.severity
        return "critical" if self.trigger.get("type") in ("cron", "date") else "normal"


# ---------------------------------------------------------------- handlers

async def harvest_hermes(ctx: JobContext):
    """收割 dev 本机 Hermes 用量（sqlite 只读 + 降级复制）。"""
    from hub import harvest

    def run():
        local = ctx.open_conn()
        try:
            return harvest.harvest_hermes(local if local is not None else ctx.conn,
                                          ctx.statedb_path)
        finally:
            if local is not None:
                local.close()

    return await asyncio.to_thread(run)


async def harvest_claw(ctx: JobContext):
    """跨机收割 claw 用量（SSH 隧道 / 只读复制）。"""
    from hub import harvest

    def run():
        local = ctx.open_conn()
        try:
            return harvest.harvest_claw(local if local is not None else ctx.conn, ctx.opts)
        finally:
            if local is not None:
                local.close()

    return await asyncio.to_thread(run)


async def score_pending(ctx: JobContext):
    from hub import score
    r = await score.score_pending(ctx.conn, limit=20)
    if r.get("pending"):
        log.info("score: %s", r)
    return r


async def _real_exec(cmd):
    """生产投递执行器（12-17）：唯一显式声明「我要真实执行子进程」的地方。

    plans.push_draft_for_approval / approve_and_push 已改 fail-closed（不传 executor
    = dry_run），因此生产调用方必须显式传本函数，否则会静默不投递。
    """
    proc = await asyncio.create_subprocess_exec(*cmd)
    await proc.wait()
    return proc


async def nightly_plan(ctx: JobContext):
    """生成明日计划 + 立即定稿推送。

    生成即发布串在同一作业里，杜绝「21:30 生成 / 21:40 发布」之间的竞态
    （12-09 实测：CLI 落库比作业结束晚 2 分钟 → 发布早于落库）。
    """
    from hub import nightly, plans

    r = await nightly.generate_plan(ctx.conn, ctx.opts)
    if r.get("status") == "ok_saved":
        try:
            pr = await plans.push_draft_for_approval(
                ctx.conn, tomorrow_plan_date(),
                ctx.opt("claw_ssh", "root@claw.sunrong.site"),
                executor=_real_exec)
            log.info("nightly plan: 草案已推送待批准 -> %s", pr)
        except Exception:
            log.exception("nightly plan: 定稿/推送失败")
    return r


async def weekly_report(ctx: JobContext):
    from hub import report
    return await report.push_weekly(ctx.conn, ctx.opts)


async def intel_digest(ctx: JobContext):
    from hub import digest

    summarizer = None
    if ctx.opt("minimax_api_key"):
        summarizer = digest.make_minimax_summarizer(
            ctx.opt("minimax_api_key"),
            ctx.opt("minimax_base_url", "https://api.minimaxi.com/v1"),
            ctx.opt("minimax_model", "MiniMax-M3.1-Flash"))
    return await digest.push_digest(ctx.conn, ctx.opts, summarizer=summarizer)


async def feishu_push(ctx: JobContext, text: str):
    """推一条飞书消息（走 hermes CLI 子进程）。"""
    p = await asyncio.create_subprocess_exec(
        ctx.opt("hermes_cli", "/root/.local/bin/hermes"),
        "send", "--to", "feishu", text)
    await p.wait()


async def _reflect(ctx: JobContext, *, days=1, period=None, label="反思", entropy=False):
    from hub import reflector

    async def push(text):
        await feishu_push(ctx, "[今日反思]\n" + text)

    return await reflector.run_reflection(ctx.conn, ctx.opts, push=push, days=days,
                                          period=period, label=label,
                                          entropy=entropy)


async def nightly_reflect(ctx: JobContext):
    return await _reflect(ctx, days=1, label="反思")


async def weekly_reflect(ctx: JobContext):
    week = datetime.now(CST).strftime("%G-W%V")
    return await _reflect(ctx, days=7, period="weekly:%s" % week,
                          label="周反思", entropy=True)


async def cost_guard(ctx: JobContext):
    from hub import cost_guard as cg

    async def push(text):
        await feishu_push(ctx, text)

    return cg.check(ctx.conn, ctx.opts, push=push)


async def nightly_plan_publish(ctx: JobContext):
    """定稿并推送。

    nightly 生成的是 draft，plan_approve 只有 MCP 工具、没人自动调用
    → 计划永远停在 draft，claw 的 today-plan.txt 自 12-07 起就没更新过（12-08 实测）。
    22:15 在 22:00 生成之后 15 分钟跑：定稿（approved）+ 推 claw。
    """
    from hub import plans

    tomorrow = tomorrow_plan_date()
    row = ctx.conn.execute("SELECT status FROM plans WHERE plan_date=?",
                           (tomorrow,)).fetchone()
    if row is None:
        log.info("nightly plan publish: %s 无计划，跳过", tomorrow)
        return None
    if row["status"] == "draft":
        log.info("nightly plan publish: %s 待批准，跳过（严格批准制）", tomorrow)
        return None
    # 12-17：executor 必须显式传（plans.approve_and_push 已改 fail-closed，
    # 不传 executor = dry_run 不投递）。用模块级 _real_exec（唯一真实执行声明处）。
    r = await plans.approve_and_push(
        ctx.conn, tomorrow, ctx.opt("claw_ssh", "root@claw.sunrong.site"),
        executor=_real_exec)
    log.info("nightly plan publish: %s -> %s", tomorrow, r)
    return r


async def claw_heartbeat(ctx: JobContext):
    """claw 存活探测（故障解耦归 hub：claw 宕机由 hub 发现并告警）。

    告警走 dev 本机飞书（不依赖被监控的 claw），但**必须经 alerting 统一出口**：
    12-14 改造前直接调 health.notify_feishu，投递失败只落日志、无台账，
    于是「存活告警本身发不出去」这件事没人知道——监控链最脆弱的一环恰好无监控。
    """
    from hub import alerting, health

    r = health.check_claw(ctx.conn, ctx.opts)
    if r["alert"]:
        level = (alerting.LEVEL_INFO if r["alive"] else alerting.LEVEL_CRITICAL)
        await alerting.send_async(
            ctx.conn, level, "health:claw",
            "[hub 恢复通知] claw 已恢复" if r["alive"]
            else "[hub 存活告警] claw 连续 %d 次探测失败" % r["fail_streak"],
            r["alert"], dedup_key="health:claw:state", cooldown_s=0
            if r["alive"] else 1800, opts=ctx.opts)
    return r


async def dev_heartbeat(ctx: JobContext):
    """hermes-dev 本机心跳探测（读 ticker 文件，不走 SSH）。

    与 claw_heartbeat 同款防抖：连续 2 次失败才告警，恢复发恢复通知；
    告警同样必须走 alerting 统一出口（落 alert_log，可审计）。
    """
    from hub import alerting, health

    r = health.check_dev(ctx.conn, ctx.opts)
    if r["alert"]:
        level = (alerting.LEVEL_INFO if r["alive"] else alerting.LEVEL_CRITICAL)
        await alerting.send_async(
            ctx.conn, level, "health:dev",
            "[hub 恢复通知] hermes-dev 已恢复" if r["alive"]
            else "[hub 存活告警] hermes-dev 连续 %d 次探测失败" % r["fail_streak"],
            r["alert"], dedup_key="health:dev:state", cooldown_s=0
            if r["alive"] else 1800, opts=ctx.opts)
    return r


async def game_probe(ctx: JobContext):
    """game 基础设施探针（SSH 可达 + Vault mybrain git 状态，只读）。

    game 不在 PAOS 关键路径上（Vault/博客），故告警级别用 warning 而非 critical；
    同样走 alerting 统一出口（落 alert_log 可审计）。
    """
    from hub import alerting, host_probe

    r = host_probe.check_game(ctx.conn, ctx.opts)
    if r["alert"]:
        level = (alerting.LEVEL_INFO if r["alive"] else alerting.LEVEL_WARNING)
        await alerting.send_async(
            ctx.conn, level, "host:game",
            "[hub 恢复通知] game 已恢复" if r["alive"]
            else "[hub 存活告警] game 连续 %d 次探测失败" % r["fail_streak"],
            r["alert"], dedup_key="host:game:state", cooldown_s=0
            if r["alive"] else 1800, opts=ctx.opts)
    return r


async def tunable_guard(ctx: JobContext):
    """P1 受控自改进护栏：策略参数变更生效 24h 后运行指标恶化 → 自动回滚 + 告警。"""
    from hub import alerting, tunables

    rolled = tunables.auto_guard(ctx.conn)
    for ch in rolled:
        try:
            await alerting.send_async(
                ctx.conn, alerting.LEVEL_WARNING, "tunables",
                "策略参数自动回滚 #%s %s：%s → %s" % (
                    ch["id"], ch["name"], ch["new_value"], ch["old_value"]),
                ch.get("rollback_reason") or "",
                dedup_key="tunables:auto_rollback:%s" % ch["id"],
                opts=ctx.opts)
        except Exception:
            log.exception("tunable_guard 告警推送失败 change=%s", ch.get("id"))
    return {"rolled_back": len(rolled)}


async def watchdog(ctx: JobContext):
    """反向巡检（L5）：不依赖作业自报，主动查「沉默的故障」。

    为什么需要：`_tracked` 只在**作业真的跑起来并失败**时才告警。三类故障能绕过它：

      1. **告警通道自身坏了** —— 12-14 实测 `_notify` 只 `log.exception`，
         飞书 token 失效/网络断时所有告警凭空消失，而系统自以为在监控。
         → 查 `alert_log` 里 delivered=0 的记录。
      2. **作业根本没跑** —— 进程卡死、scheduler 停摆、misfire 吞掉，
         连一条失败记录都不会有，`consecutive_failures` 永远是 0。
         → 查 `last_success_at` 陈旧（超过 JobSpec.stale_after_minutes）。
      3. **失败后长期未恢复** —— `_tracked` 只在失败当次告警一次，
         之后连续失败若被冷却吞掉就再没人提。
         → 同样由 `last_success_at` 陈旧覆盖（失败不会更新它）。

    关键设计：判据只看「最近一次成功距今多久」。这一个量同时覆盖「没跑」和
    「跑了但一直失败」，不需要分别判断，也不会因为作业内部错误信息变化而漏报。

    自指保护：跳过自己（watchdog 的 last_success_at 由 _tracked 正常维护，
    但它在跑的时候当然还没更新，不能自己告自己）。
    """
    from hub import alerting, scheduler_obs

    now = datetime.now(timezone.utc)
    states = {s["job_id"]: s for s in scheduler_obs.snapshot(ctx.conn)}
    findings = []

    # ---- 1) 告警通道是否在静默丢消息（这是「告警的告警」，必须有）
    bad = alerting.undelivered(ctx.conn, since_hours=6, limit=10)
    if bad:
        detail = "\n".join("  %s %s / %s: %s" % (b["created_at"], b["source"],
                                                 b["title"][:40], (b["error"] or "")[:80])
                           for b in bad[:5])
        await alerting.send_async(
            ctx.conn, alerting.LEVEL_CRITICAL, "watchdog",
            "[hub 告警通道故障] 最近 6 小时有 %d 条告警未送达" % len(bad),
            detail, dedup_key="watchdog:undelivered", cooldown_s=6 * 3600,
            opts=ctx.opts)
        findings.append("undelivered=%d" % len(bad))

    # ---- 2) 作业陈旧：最近一次成功距今超过该作业的 stale_after_minutes
    for spec in JOBS:
        if not spec.stale_after_minutes or spec.id == "watchdog":
            continue
        st = states.get(spec.id)
        if not st or not int(st.get("total_runs") or 0):
            continue  # 从未跑过的作业由启动日志负责，不算陈旧
        anchor = scheduler_obs._parse(st.get("last_success_at"))
        if anchor is None:
            anchor = scheduler_obs._parse(st.get("updated_at"))
        if anchor is None:
            continue
        age_min = (now - anchor).total_seconds() / 60
        if age_min <= spec.stale_after_minutes:
            continue
        err = (st.get("last_error") or "")[:200]
        await alerting.send_async(
            ctx.conn, alerting.LEVEL_CRITICAL, "watchdog",
            "[hub 作业陈旧] %s 已 %.1f 小时未成功（阈值 %.1f 小时）"
            % (spec.id, age_min / 60, spec.stale_after_minutes / 60),
            "最近成功: %s\n连续失败: %s\n最近错误: %s"
            % (st.get("last_success_at") or "从未", st.get("consecutive_failures"),
               err or "（无错误记录——说明作业根本没被触发）"),
            dedup_key="watchdog:stale:%s" % spec.id, cooldown_s=6 * 3600,
            opts=ctx.opts)
        findings.append("stale:%s(%.1fh)" % (spec.id, age_min / 60))

    if findings:
        log.warning("watchdog 发现问题: %s", ", ".join(findings))
    return {"findings": findings, "checked_jobs": len(states)}


async def projection_guard(ctx: JobContext):
    """L4 投影体检：权威源与投影逐字节比对，漂移即从权威源重建并按 L5 出口告警。

    与 watchdog 的分工：watchdog 查「作业有没有跑」（台账 last_success_at），
    这里查「跑完之后产物对不对」（内容 hash）。两者都不可省——作业成功但
    投影写坏了，watchdog 看不见；投影对了但作业没跑，verify 也会说 no_source。
    06:30 跑在 07:00 晨间简报读 today-plan.txt 之前：漂移有 30 分钟被修好。
    """
    from hub import alerting, projections

    rs = await projections.verify_all(ctx.conn, opts=ctx.opts)
    findings = []
    for r in rs:
        if r.get("skipped") or r.get("ok"):
            continue
        pid = r["id"]
        fix = await projections.push(ctx.conn, pid, opts=ctx.opts, force=True)
        fixed = bool(fix.get("ok"))
        findings.append("%s:%s" % (pid, "rebuilt" if fixed else "rebuild_failed"))
        await alerting.send_async(
            ctx.conn,
            alerting.LEVEL_WARNING if fixed else alerting.LEVEL_CRITICAL,
            "projection:%s" % pid,
            "[hub 投影漂移] %s %s" % (pid, "已自动重建" if fixed else "重建失败"),
            "期望 hash: %s\n远端 hash/错误: %s\n校验错误: %s\n重建错误: %s"
            % (r.get("expected"), r.get("actual") if r.get("drift") else r.get("error"),
               r.get("error"), fix.get("error")),
            dedup_key="projection:%s:drift" % pid, cooldown_s=6 * 3600, opts=ctx.opts)
    if findings:
        log.warning("projection_guard 发现漂移: %s", ", ".join(findings))
    return {"checked": len(rs), "findings": findings}


async def nightly_plan_catchup(ctx: JobContext):
    """启动补跑：服务在 21:30 整个下线时，APScheduler 重启后只算下一个未来触发点，
    21:30 永远不会补跑（12-07 的计划就是这么丢的，journal 全天无 nightly 记录）。
    修法：启动时检查明日计划是否缺失，缺失就立刻生成（幂等：已存在则跳过）。

    开关默认关闭：12-09 实测默认 True 时，任何构造 scheduler 的场合
    （pytest / 一次性脚本）都会真的 spawn hermes CLI 生成计划；而测试 conn
    没有 fixed_blocks 行 → prompt 里 fixed=[] → plans.py 拿真实 kv_config
    校验必然失败 → oneshot 里的 agent 无限重试到超时（单日 40 个并发 oneshot、
    烧掉约 8700 万 cache_read）。生产由 main.py 显式传 nightly_catchup=True。
    """
    if not ctx.opt("nightly_catchup", False):
        log.info("nightly plan catchup: 已禁用，跳过")
        return None
    from hub import nightly, plans

    tomorrow = tomorrow_plan_date()
    has = ctx.conn.execute("SELECT id FROM plans WHERE plan_date=?",
                           (tomorrow,)).fetchone()
    if has:
        log.info("nightly plan catchup: %s 已存在，跳过", tomorrow)
        return None
    r = await nightly.generate_plan(ctx.conn, ctx.opts)
    log.info("nightly plan catchup: %s -> %s", tomorrow, r["status"])
    # 补跑也要定稿+推送：否则重启后用户仍然看不到当日计划
    if r.get("status") == "ok_saved":
        try:
            pr = await plans.push_draft_for_approval(
                ctx.conn, tomorrow, ctx.opt("claw_ssh", "root@claw.sunrong.site"),
                executor=_real_exec)
            log.info("nightly plan catchup: 草案已推送待批准 -> %s", pr)
        except Exception:
            log.exception("nightly plan catchup: 定稿/推送失败")
    return r


async def doc_guard(ctx: JobContext):
    """工程文档完整性检查（只读）：Vault/代码/调度三源校验，结果快照落 kv_config。

    只读任务：不自动改文档、不修 ADR、不提交 Git；critical/high 走 L5 统一告警。
    """
    from hub import alerting, engineering

    def work():
        local = ctx.open_conn()
        try:
            conn = local if local is not None else ctx.conn
            res = engineering.run_checks(ctx.opts)
            engineering.store_snapshot(conn, res)
            return res
        finally:
            if local is not None:
                local.close()

    res = await asyncio.to_thread(work)
    bad = [f for f in res["findings"] if f["severity"] in ("critical", "high")]
    if bad:
        body = "\n".join("%s %s %s: %s" % (f["severity"], f["rule"], f["target"],
                                           f["message"]) for f in bad[:10])
        await alerting.send_async(
            ctx.conn, alerting.LEVEL_WARNING, "doc_guard",
            "[hub 工程文档健康] %d 项需处理（%s）" % (len(bad), res["status"]),
            body, dedup_key="doc_guard:findings", cooldown_s=6 * 3600,
            opts=ctx.opts)
        log.warning("doc_guard 发现 %d 项 high/critical 文档问题", len(bad))
    return {"status": res["status"], "counts": res["counts"],
            "checked": res["checked"], "findings": len(res["findings"])}


def tomorrow_plan_date():
    """明日计划日期（CST）。nightly 生成与定稿发布必须指向同一个日期。"""
    return (datetime.now(CST) + timedelta(days=1)).strftime("%Y-%m-%d")


# ---------------------------------------------------------------- registry

# 夜间阶梯全部落在 22:00-08:00 阿里云 4 折窗口内：
# 22:00 计划 → 22:15 发布 → 22:30 反思 → 22:45 情报 → 周日 22:50 周反思 → 周日 23:10 周报。
#
# stale_after_minutes 口径：约为周期 × 3（给足 misfire 补跑与一次重试的余量）。
# 超过它就说明「要么根本没被触发，要么连续失败」——watchdog 据此告警。
# 一次性作业（date）填 None：跑完即出册，没有「陈旧」概念。
JOBS: tuple[JobSpec, ...] = (
    JobSpec("harvest_hermes", {"type": "interval", "minutes": 15}, harvest_hermes,
            stale_after_minutes=45),
    JobSpec("harvest_claw", {"type": "interval", "minutes": 15}, harvest_claw,
            enabled=lambda o: bool(o.get("claw_harvest", True)),
            stale_after_minutes=45),
    JobSpec("score_pending", {"type": "interval", "minutes": 15}, score_pending,
            stale_after_minutes=45),
    JobSpec("cost_guard", {"type": "interval", "minutes": 15}, cost_guard,
            stale_after_minutes=45),
    JobSpec("claw_heartbeat", {"type": "interval", "hours": 1}, claw_heartbeat,
            stale_after_minutes=180),
    JobSpec("dev_heartbeat", {"type": "interval", "minutes": 15}, dev_heartbeat,
            stale_after_minutes=60),
    JobSpec("game_probe", {"type": "interval", "minutes": 30}, game_probe,
            stale_after_minutes=90),
    # 巡检必须在被巡检对象之前装配、但周期极短：15 分钟一轮，故障最多压 15 分钟。
    # severity 显式 normal：它自己的失败不该因为「首次失败即告警」而刷屏，
    # 真正的告警由下一轮巡检接手。
    JobSpec("watchdog", {"type": "interval", "minutes": 15}, watchdog,
            severity="normal", stale_after_minutes=60),
    # P1 受控自改进护栏：调参生效 24h 后失败率较基线恶化 → 自动回滚并告警。
    JobSpec("tunable_guard", {"type": "interval", "minutes": 60}, tunable_guard,
            severity="normal", stale_after_minutes=180),
    # L4 投影体检：06:30 校验 claw:/root/today-plan.txt 与权威源逐字节一致；
    # 漂移自动重建（07:00 晨间简报读它之前有 30 分钟修复窗口）。
    JobSpec("projection_guard", {"type": "cron", "hour": 6, "minute": 30},
            projection_guard, stale_after_minutes=1800),
    # 工程文档完整性检查（Engineering Console V1）：Vault 文档 ↔ 代码 ↔ Job 注册表
    # 每日 07:30 只读校验；最近一次结果快照落 kv_config（不建表），high/critical 告警。
    JobSpec("doc_guard", {"type": "cron", "hour": 7, "minute": 30}, doc_guard,
            stale_after_minutes=1800),
    JobSpec("nightly_plan", {"type": "cron", "hour": 22, "minute": 0}, nightly_plan,
            timeout=NIGHTLY_TIMEOUT, stale_after_minutes=1800),
    JobSpec("nightly_plan_publish", {"type": "cron", "hour": 22, "minute": 15},
            nightly_plan_publish, stale_after_minutes=1800),
    JobSpec("nightly_reflect", {"type": "cron", "hour": 22, "minute": 30}, nightly_reflect,
            timeout=REFLECT_TIMEOUT, stale_after_minutes=1800),
    JobSpec("intel_digest", {"type": "cron", "day_of_week": "fri", "hour": 22,
                             "minute": 45}, intel_digest, stale_after_minutes=10800),
    JobSpec("weekly_reflect", {"type": "cron", "day_of_week": "sun", "hour": 22,
                               "minute": 50}, weekly_reflect,
            timeout=REFLECT_TIMEOUT, stale_after_minutes=10800),
    JobSpec("weekly_report", {"type": "cron", "day_of_week": "sun", "hour": 23,
                              "minute": 10}, weekly_report, stale_after_minutes=10800),
    # 一次性启动补跑：窗口只需覆盖启动瞬间，不做 3600（测试已豁免该 id）
    JobSpec("nightly_plan_catchup", {"type": "date", "run_now": True},
            nightly_plan_catchup, timeout=NIGHTLY_TIMEOUT, misfire=600),
)
