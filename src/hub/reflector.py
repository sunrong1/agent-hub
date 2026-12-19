"""反思循环：调度在 hub，推理下沉 Hermes；笔记落 reflections 表 + Vault，摘要推飞书。
降级：选手不可用 → 模板版（纯统计），不静默。提案只记录不自动生效（批准制）。"""
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from hub import vault
from hub.adapters.hermes import HermesAdapter, read_default_model

log = logging.getLogger("hub.reflector")
# 推送摘要上限：500 太短会腰斩正文（12-16 笔记 1648 字，前 500 只到提案标题）。
# 飞书插件 hermes max_message_length=8000（超长自动分片），取 4000 作护栏，
# 实际等于不截断（当前全部反思笔记 1.2–1.8KB），超出时仍保提案块在末尾。
PUSH_SUMMARY_CHARS = 4000
# 12-17 A：上轮提案回执的单条文本/理由截断上限（防 prompt 膨胀）
PROPOSAL_TEXT_CHARS = 220
PROPOSAL_NOTE_CHARS = 120

from hub import prompts

REFLECT_TASK = prompts.load("reflect_task")


def collect_stats(conn, days=1):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def q(sql):
        return conn.execute(sql, (since,)).fetchone()[0]

    return {
        "eval_runs": q("SELECT COUNT(*) FROM eval_runs WHERE created_at>=?"),
        "eval_ok": q("SELECT COUNT(*) FROM eval_runs WHERE created_at>=? AND status='ok'"),
        "verifier_pass": q("SELECT COUNT(*) FROM verifier_checks WHERE created_at>=? AND result='pass'"),
        "verifier_fail": q("SELECT COUNT(*) FROM verifier_checks WHERE created_at>=? AND result='fail'"),
        "calls_harvested": q("SELECT COUNT(*) FROM model_calls WHERE harvested_at>=?"),
        # p1：eval 的确定性 verifier 判定数（写工具门禁不计入）
        "verifier_judged": q("SELECT COUNT(*) FROM verifier_checks "
                             "WHERE target='eval' AND created_at>=? "
                             "AND result IN ('pass','fail')"),
        "plans_approved": q("SELECT COUNT(*) FROM plans WHERE approved_at>=?"),
    }


def _behavior_context(conn, today):
    """12-11：对账原料——当日公司记录 + 当日个人计划任务清单。取不到给占位，不编造。"""
    from hub import worklog as _worklog
    wl = _worklog.get_worklog(conn, today) or {}
    plan_titles = []
    row = conn.execute("SELECT draft_json FROM plans WHERE plan_date=?", (today,)).fetchone()
    if row and row[0]:
        try:
            plan_titles = [f"{t.get('start','')} {t.get('title','')[:40]}"
                           for t in json.loads(row[0]).get("tasks", [])]
        except (ValueError, json.JSONDecodeError, AttributeError):
            pass
    return {
        "worklog_today": wl.get("summary") or "（今日无公司记录——对账段只能依据计划侧数据）",
        "plan_today": plan_titles or ["（今日无个人计划）"],
    }


def prior_proposals_context(conn, today, limit=3):
    """12-17 A：近 3 期提案回执（文本/状态/决策理由/距今天数），供反思官做未落地追问。

    治理背景：12-12~12-16 连续五篇反思头条都是同一个 judge 积压问题，提案几乎同构，
    却无一篇追问「上轮提案为什么没落地」——因为 prompt 里根本没有上轮提案的决策信息。
    本函数只做事实回灌（不替模型下结论）；当期自身提案排除，避免重跑反思自我循环。
    """
    rows = conn.execute(
        "SELECT period, proposals_json FROM reflections").fetchall()
    cur = "daily:%s" % today
    items = []
    for r in rows:
        period = r["period"]
        if period == cur or not period or not period.startswith("daily:"):
            continue
        date_part = period.split(":", 1)[1]
        items.append((date_part, period, r["proposals_json"]))
    items.sort(key=lambda x: x[0], reverse=True)
    items = items[:limit]
    if not items:
        return "（无历史提案——首期反思，无上轮提案可回灌）"
    out = []
    for date_part, period, pj in items:
        try:
            props = json.loads(pj) if pj else []
        except (ValueError, TypeError):
            props = []
        if not props:
            continue
        try:
            age = (datetime.strptime(today, "%Y-%m-%d")
                   - datetime.strptime(date_part, "%Y-%m-%d")).days
            age_txt = "%d 天前" % age
        except ValueError:
            age_txt = "日期未知"
        out.append("- %s（%s）" % (period, age_txt))
        for p in props:
            note = p.get("decision_note")
            text = (p.get("text") or "").strip()
            # 护栏：单条提案截断（12-15 的 console 方案提案 >1000 字，直灌会撑爆 prompt，
            # 且反思官只需「主题+状态+理由」判断未落地根因，不需要实现细节全文）
            if len(text) > PROPOSAL_TEXT_CHARS:
                text = text[:PROPOSAL_TEXT_CHARS] + "…（已截断）"
            line = "    [%s] %s" % (p.get("status", "pending"), text)
            if note:
                note = note.strip()
                if len(note) > PROPOSAL_NOTE_CHARS:
                    note = note[:PROPOSAL_NOTE_CHARS] + "…"
                line += " ｜决策理由：%s" % note
            out.append(line)
    return "\n".join(out) if out else "（无历史提案——首期反思，无上轮提案可回灌）"


def _push_text(conn, period, note, limit=None):
    """推送文本：摘要 + 改进提案全文。

    12-17 改：原来裸推 note[:500]——提案章节在笔记末尾，永远被截掉
    （12-16 的推送恰好断在「## 改进提案」标题后的第一条开头），提案只活在 DB 里。
    现在摘要停在提案章节之前，再把结构化提案（含已决状态）完整附在末尾。
    P1：摘要上限改为可调参数 reflector.push_summary_chars（白名单动态参数）。
    """
    from hub import proposals, tunables
    if limit is None:
        limit = tunables.get(conn, "reflector.push_summary_chars", PUSH_SUMMARY_CHARS)
    try:
        props = proposals.list_proposals(conn, period=period).get("proposals", [])
    except Exception:
        log.exception("reflector: 读取提案失败，推送退回纯摘要 period=%s", period)
        props = []
    head = note
    if props:
        # _SECTION_RE 是行级 ^ 锚点（未带 M 标志），重编译补上 re.M 再定位章节起点
        m = re.compile(proposals._SECTION_RE.pattern, re.M).search(note)
        if m:
            head = note[:m.start()]
    text = head.strip()[:limit]
    if props:
        text += "\n\n== 改进提案 ==\n" + "\n".join(
            "%s [%s] %s" % (p.get("id"), p.get("status", "pending"), p.get("text", ""))
            for p in props)
    return text


def _build_adapter(opts):
    """反思专属模型：默认 MiniMax-M4/minimax-cn，可用 opts 覆盖（空值=不传，回退 config default）。

    12-18：dev 的 model.default 改为 qwen4-max（日常对话/模拟面试），
    反思不再跟着主机默认走，显式绑 M4（推理/长输出/单价更适合离线批量反思）。
    """
    dm = read_default_model(opts.get("hermes_config", "/root/.hermes/config.yaml"))
    return HermesAdapter(
        cli_path=opts.get("hermes_cli", "/root/.local/bin/hermes"),
        default_model=dm,
        model=(opts.get("reflect_model", "MiniMax-M4") or None),
        provider=(opts.get("reflect_provider", "minimax-cn") or None),
    )


async def run_reflection(conn, opts, adapter=None, executor=None, push=None,
                         days=1, period=None, label="反思", entropy=False):
    tz = timezone(timedelta(hours=8))
    today = datetime.now(tz).strftime("%Y-%m-%d")
    period = period or f"daily:{today}"
    stats = collect_stats(conn, days)
    # 12-11：对账原料并入 stats（同一 JSON 注入 prompt，无需改 adapter 接口）
    stats.update(_behavior_context(conn, today))
    # 12-11：北极星从 kv_config 注入（SSOT）；缺失给保守占位，保证 format 不炸
    ns_row = conn.execute("SELECT value FROM kv_config WHERE key='north_star'").fetchone()
    north_star = ns_row["value"] if ns_row else "（kv_config 未配置 north_star）"
    if adapter is None:
        adapter = _build_adapter(opts)
    # 2026-12-10 P0：240s 实测不够（同类 nightly 任务 240s 被反复击穿已改 900s），
    # 反思未同步调整 → 降级率 2/3。
    # 12-18：外层 JobSpec 预算 600s（jobs.REFLECT_TIMEOUT），内层上限必须**小于**它，
    # 否则外层先杀内层（12-17 故障形态）。留 60s 给落库 + 写提案 + 推飞书。
    # 平时反思实测 70–135s，540s 充裕。
    timeout_s = min(int(opts.get("reflect_timeout_s", 540)), 540)
    r = await adapter.run(REFLECT_TASK.format(
        stats=json.dumps(stats, ensure_ascii=False), north_star=north_star,
        prior_proposals=prior_proposals_context(conn, today)),
        timeout_s=timeout_s)
    degraded = r.status != "ok" or not r.answer
    note = (r.answer if not degraded else
            "（降级模板版，选手不可用）运行统计：\n" + json.dumps(stats, ensure_ascii=False, indent=1))
    # P2-4：ON CONFLICT 只更新 findings/status，不碰 proposals_json——
    # 旧版 INSERT OR REPLACE 重跑会把整行替换，冲掉周环已批准的提案台账。
    conn.execute(
        "INSERT INTO reflections(period,findings_json,status,proposals_json) "
        "VALUES(?,?,'new','[]') "
        "ON CONFLICT(period) DO UPDATE SET findings_json=excluded.findings_json,status='new'",
        (period, json.dumps({"note": note, "stats": stats, "degraded": degraded,
                             "degraded_reason": r.status if degraded else None},
                            ensure_ascii=False)))
    conn.commit()
    # 结构化抽取「改进提案」章节，按 id 合并保留已决定提案（降级笔记抽不到→空列表）
    from hub import proposals
    proposals.write_proposals(conn, period, note)
    if entropy:
        # E1：周反思追加确定性熵审计小节（数字来自 entropy_stats，模型不得改写）
        from hub import entropy as _entropy
        estats = _entropy.entropy_stats(conn, days=days)
        note = note + _entropy.format_section(estats)
        conn.execute("UPDATE reflections SET findings_json=? WHERE period=?",
                     (json.dumps({"note": note, "stats": stats, "degraded": degraded,
                                  "degraded_reason": r.status if degraded else None,
                                  "entropy": estats}, ensure_ascii=False), period))
        conn.commit()
    w = await vault.vault_write(conn, "life", f"{label}-{today}", note,
                                executor=executor,
                                ssh_host=opts.get("vault_ssh", "root@game.sunrong.site"))
    if push:
        await push(_push_text(conn, period, note))
    return {"period": period, "degraded": degraded, "vault": w.get("ok", False)}
