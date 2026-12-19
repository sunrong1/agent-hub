"""21:30 计划草案：派任务给 Hermes，由其调用 plan_save MCP 工具落库。"""
import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone

from hub.adapters.hermes import HermesAdapter, read_default_model

log = logging.getLogger("hub.nightly")
# 12-18：工具面收敛到 hub MCP。实测 11 次 22:00 oneshot 会话里，落库前 assistant 轮数
# 呈双峰（好日子 1~3 轮 / 坏日子 18~55 轮），落库前工具调用累计 terminal 112、
# execute_code 45、search_files 15 —— 全是与生成计划无关的环境探索。
# `-t hub` 物理禁用 terminal/execute_code/file/web/browser/skills，只留 hub MCP。
PLAN_TOOLSETS = ["hub"]

from hub import prompts

PLAN_TASK = prompts.load("plan_task")


async def generate_plan(conn, opts, adapter=None):
    tz = timezone(timedelta(hours=8))
    tomorrow_dt = datetime.now(tz) + timedelta(days=1)
    tomorrow = tomorrow_dt.strftime("%Y-%m-%d")
    # 12-18：toolsets 收敛后 agent 不再能跑 `date`，周几必须由 prompt 直接给
    weekday_cn = "一二三四五六日"[tomorrow_dt.weekday()]
    row = conn.execute("SELECT value FROM kv_config WHERE key='fixed_blocks'").fetchone()
    if row is None:
        # 12-09 实测：配置缺失时静默用 [] 会让 prompt 里的 fixed 与 plans.py 的
        # kv_config 校验必然不一致 → oneshot 里的 agent 无限重试到超时。
        # 宁可立刻失败，也不静默降级烧 token。
        raise RuntimeError(
            "kv_config 缺少 fixed_blocks，拒绝生成计划（配置缺失时静默降级为 [] "
            "会让 plan_save 校验必然失败，agent 无限重试）")
    fixed = row["value"]
    # 12-08 实测根因：把 raw 字符串塞 prompt → LLM 写成字符串 → save_plan 类型不匹配
    # → agent 反复重试到超时。改成传**已解析的数组文本**，并在 prompt 里要求必须是数组。
    try:
        fixed_obj = json.loads(fixed)
        fixed_text = json.dumps(fixed_obj, ensure_ascii=False)
    except (ValueError, json.JSONDecodeError):
        fixed_obj, fixed_text = [], fixed
    # 12-11：北极星目标从 kv_config 注入（SSOT，改目标只改配置不动代码）。
    # 缺失时给一段保守默认，保证 prompt 里 {north_star} 占位符总能被替换，
    # 避免 format KeyError 让 agent 拿到残缺 prompt 又无限重试。
    ns_row = conn.execute("SELECT value FROM kv_config WHERE key='north_star'").fetchone()
    north_star = ns_row["value"] if ns_row else (
        "默认：主身份=AI Agent 应用工程师，副身份=测开架构；"
        "先定身份再定岗位，作品是复利载体，深度优先，输出优先于输入。")
    stats = json.dumps({
        "eval_runs_total": conn.execute("SELECT COUNT(*) FROM eval_runs").fetchone()[0],
        "verifier_fails": conn.execute(
            "SELECT COUNT(*) FROM verifier_checks WHERE result='fail'").fetchone()[0],
    }, ensure_ascii=False)
    # 12-11：用户点单通道。kv_config['user_directives'] = {"YYYY-MM-DD": ["条目", ...]}，
    # 仅当键等于明日日期时注入。点单项是当日骨架：不可删减，配比约束让位，
    # 但 22:30 卡点与 fixed_blocks 仍是硬边界。过期日期留着无害（永不命中）。
    directives = "今日无点单，按北极星+配比规则正常生成。"
    dr_row = conn.execute("SELECT value FROM kv_config WHERE key='user_directives'").fetchone()
    if dr_row:
        try:
            items = json.loads(dr_row["value"]).get(tomorrow) or []
            if items:
                directives = ("以下为用户亲定点单，必须全部进入明日任务且不可删减/合并丢失"
                              "（用户动作排当日用户可用时段；点单优先于 4) 的配比约束，"
                              "但 22:30 卡点与 fixed_blocks 避让仍然生效）："
                              + "；".join(str(i) for i in items))
        except (ValueError, TypeError, AttributeError):
            # 12-14（L5）：原为静默 pass。失败时 prompts 退化成「今日无点单」，
            # 用户明明点了单却没进计划——而系统看起来一切正常。
            # 这是「输入丢失」类故障，必须留痕。
            log.warning("user_directives 解析失败，本次计划不含用户点单 date=%s",
                        tomorrow, exc_info=True)
    # 12-11：公司侧要点注入（计划分层——公司时段只排占位块）。
    # 取最近 7 天内的 worklog 摘要；无记录给明确提示，避免 agent 编造公司任务。
    from hub import worklog as _worklog
    wl = _worklog.get_latest(conn)
    if not wl:
        company_digest = "（无公司工作日志——占位块 detail 写「用户次日晨更新」，不得编造）"
    else:
        # 12-18：summary 可能为 NULL/空 —— 实测 worklog id=4(12-15)/id=5(12-16) 的
        # blocks_json 与 summary 全为 NULL，只有 raw_text，而 save_worklog 保证 summary
        # 非空，说明这两条绕过了 worklog_write 写入路径。消费侧必须兜底，
        # 否则 prompt 里出现字面量 None → 计划里公司要点变成「无」，用户上报凭空消失。
        digest = (wl.get("summary") or "").strip() or (wl.get("raw_text") or "").strip()
        company_digest = (digest[:300] if digest else
                           "（工作日志为空——占位块 detail 写「用户次日晨更新」，不得编造）")
    # 个人作息/时段约束不入公开仓库：从 HUB_PERSONAL_DIR（默认 <repo>/personal）注入。
    user_profile = prompts.load_personal(
        "plan_profile", "（未配置个人档案 plan_profile.md；按通用规则安排）")
    task = PLAN_TASK.format(date=tomorrow, weekday=weekday_cn, fixed=fixed_text,
                            stats=stats, north_star=north_star,
                            directives=directives, company_digest=company_digest,
                            user_profile=user_profile)
    if adapter is None:
        dm = read_default_model(opts.get("hermes_config", "/root/.hermes/config.yaml"))
        adapter = HermesAdapter(cli_path=opts.get("hermes_cli", "/root/.local/bin/hermes"),
                                default_model=dm)
    # 240s 实测不够（CLI 全 agent 跑需要更久；基线空任务仅 7s，超时是重试而非模型慢）。
    # 12-18：工具面收敛到 `-t hub` 后实测 78.2s，内层从 900s 收到 540s，
    # 必须**小于**外层 jobs.NIGHTLY_TIMEOUT=600（留 60s 给落库轮询 + 推飞书）。
    timeout_s = int(opts.get("nightly_timeout_s", 540))
    poll_s = float(opts.get("nightly_poll_s", 2.0))

    # 12-09 实测的时序坑：CLI 是 wrapper，真正的 python3 是子进程；只 kill wrapper
    # → 子进程变孤儿继续跑。作业 07:52:52 报 timeout，孤儿 07:55:06 才落库（晚 2 分钟）。
    # 于是「计划晚于作业结束」：下游按固定时刻定稿发布（21:40）会早于落库 → 发布上一版，
    # 再被随后的 upsert 打回 status='draft'。
    # 修法：边跑边轮询落库；新计划一落地立刻取消 CLI（_exec 会连进程组一起杀）并返回 ok_saved。
    #
    # 判「新计划落地」不能只看「明天有没有计划行」：save_plan 是 UPSERT 且**保留原
    # created_at**（不能用时间戳判新旧），而明天这一行往往已经存在
    # （如 12-09 07:55 补跑已生成 12-10）。只看存在性会立刻命中旧行 → 取消 CLI →
    # 新计划根本没生成，还把旧版发布出去。必须比对 draft_json 内容是否变化。
    before = conn.execute("SELECT id, draft_json FROM plans WHERE plan_date=?",
                          (tomorrow,)).fetchone()
    before_key = (before["id"], before["draft_json"]) if before else None

    run_task = asyncio.create_task(
        adapter.run(task, timeout_s=timeout_s, toolsets=PLAN_TOOLSETS))
    deadline = time.monotonic() + timeout_s + 30
    landed = False
    while True:
        row = conn.execute("SELECT id, draft_json FROM plans WHERE plan_date=?",
                           (tomorrow,)).fetchone()
        now_key = (row["id"], row["draft_json"]) if row else None
        if now_key is not None and now_key != before_key:
            landed = True
            break
        if run_task.done():
            break
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(poll_s)

    if not run_task.done():
        run_task.cancel()
    r = None
    try:
        r = await run_task
    except asyncio.CancelledError:
        pass  # landed 已由上面轮询判定，取消是预期路径，不是失败
    except Exception:
        # 异常的替代路径已有兜底（后面按「是否落库」判 ok_saved / timeout），
        # 但原始异常要留痕，否则排查时只能看到 timeout，看不到真因。
        log.warning("nightly CLI 异常退出（结果以落库为准）", exc_info=True)

    if landed:
        return {"status": "ok_saved", "answer": "",
                "note": "以落库为准；CLI 已被取消（进程组已清理）"}
    # CLI 自己正常跑完：它说 ok 且计划行在 → 以落库为准（内容与既有版本相同也算）
    if r is not None and getattr(r, "status", "") == "ok":
        saved = conn.execute("SELECT id FROM plans WHERE plan_date=?",
                             (tomorrow,)).fetchone()
        if saved:
            return {"status": "ok_saved", "answer": "",
                    "note": "以落库为准；CLI 正常结束（内容与既有版本一致）"}
    saved = conn.execute("SELECT id FROM plans WHERE plan_date=?", (tomorrow,)).fetchone()
    if saved and before_key is None:
        return {"status": "ok_saved", "answer": "",
                "note": "以落库为准；CLI 进程滞留超时不影响结果"}
    return {"status": "timeout", "answer": "",
            "note": f"未落库；timeout_s={timeout_s}", "raw": ""}
