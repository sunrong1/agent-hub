"""计划存/批。fixed_blocks 基准=kv_config；22:30 后不排任务；批准产出摘要供晨间提醒。"""
import json
import logging
from datetime import datetime

logger = logging.getLogger("hub.plans")


def _fixed(conn):
    row = conn.execute("SELECT value FROM kv_config WHERE key='fixed_blocks'").fetchone()
    return json.loads(row["value"]) if row else []


_WD = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']


def _block_applies(name, plan_date):
    """块名可带周几标记（如 锻炼(周日)/亲子实验(周六/周日)）：
    无标记=每日生效；有标记=仅标记日生效。用于晨间摘要按 plan_date 过滤。"""
    if not plan_date:
        return True
    try:
        wd = _WD[datetime.strptime(str(plan_date), "%Y-%m-%d").weekday()]
    except (ValueError, TypeError):
        return True
    tokens = [t for t in _WD if t in (name or "")]
    return (not tokens) or (wd in tokens)


def _summary(draft, plan_date=None):
    """12-11 用户口径：文字为主，仅『任务时间块』用表格；事项取短标签。"""
    import re
    head = f"明日计划（{plan_date}）" if plan_date else "明日计划"
    lines = [head]
    fb = [b for b in draft.get("fixed_blocks", [])
          if _block_applies(b.get("name", ""), plan_date)]
    if fb:
        lines.append("固定块：" + "；".join(f"{b['name']} {b['start']}-{b['end']}" for b in fb))
    rows = []
    for t in sorted(draft.get("tasks", []), key=lambda x: x.get("start", "")):
        raw = (t.get("title", "") or "").replace("|", "｜").replace("\n", "").strip()
        core = re.sub(r"^(【[^】]*】\s*)+", "", raw)
        bare = re.sub(r"（[^（）]*）", "", core)
        first = re.split("[：:。]", bare or core, 1)[0].strip() or core
        if len(first) > 40:
            first = first[:40] + "…"
        rows.append(f"| {t.get('start', '')}-{t.get('end', '')} | {first} |")
    lines.append("任务时间块：\n| 时间 | 事项 |\n|---|---|\n" + "\n".join(rows))
    return "\n".join(lines)


def save_plan(conn, plan_date, draft, generated_by=None, agent_id="unknown"):
    # 身份以服务端解析结果为准：客户端自报的 generated_by 不可信
    if agent_id and agent_id != "unknown":
        generated_by = agent_id
    fixed = _fixed(conn)
    # 12-08 实测根因：nightly 把 kv_config 的**原始字符串**塞进 prompt，
    # LLM 就把 fixed_blocks 写成 JSON 字符串而非数组 → 类型不匹配 → ValueError。
    # agent 拿到错误后反复重试，直到 240s 超时被 kill，plan 永不落库。
    # 修法：比较时容忍字符串形态（语义等价即放行），落库时一律归一化为规范数组。
    fb = draft.get("fixed_blocks")
    if isinstance(fb, str):
        try:
            fb = json.loads(fb)
        except (ValueError, json.JSONDecodeError):
            fb = None
    if fb != fixed:
        raise ValueError("fixed_blocks 必须与 kv_config 原样一致")
    draft = dict(draft)
    draft["fixed_blocks"] = fixed
    for t in draft.get("tasks", []):
        start = t.get("start", "")
        if start and start > "22:30":
            raise ValueError(f"22:30 后不排任务: {t.get('title')}")
    conn.execute(
        "INSERT INTO plans(plan_date,draft_json,generated_by,agent_id) VALUES(?,?,?,?) "
        "ON CONFLICT(plan_date) DO UPDATE SET draft_json=excluded.draft_json, "
        "generated_by=excluded.generated_by, agent_id=excluded.agent_id, status='draft'",
        (plan_date, json.dumps(draft, ensure_ascii=False), generated_by, agent_id))
    conn.commit()
    return {"status": "draft", "plan_date": plan_date}


def approve_plan(conn, plan_date, edits=None):
    row = conn.execute("SELECT status,draft_json FROM plans WHERE plan_date=?",
                       (plan_date,)).fetchone()
    if row is None:
        raise ValueError("plan not found")
    draft = json.loads(row["draft_json"])
    if row["status"] == "approved":
        return {"status": "already_approved", "summary": _summary(draft, plan_date)}
    if edits:
        draft.update(edits)
    conn.execute(
        "UPDATE plans SET status='approved', approved_json=?, "
        "approved_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE plan_date=?",
        (json.dumps(draft, ensure_ascii=False), plan_date))
    conn.commit()
    return {"status": "approved", "summary": _summary(draft, plan_date)}


def resolve_executor(executor):
    """投递执行器的唯一解析口径（12-17 收敛）。

    原则：**投递手段绝不猜**。调用方必须显式给 executor；不给 = dry_run
    （只改 DB，零外部副作用），返回 (None, True)。给了就原样返回 (executor, False)。

    为什么需要它：同一个坑已踩三次——12-14 projections 的 host_default 猜了生产主机
    （测试把 claw 的 today-plan.txt 覆盖成「明日计划（2099-01-01）」）、12-17
    approve_and_push 的 `executor or _run`（测试真实发飞书轰炸用户）、本次
    push_draft_for_approval 同款。逐函数打补丁不可持续，原则必须只有一处定义。

    返回的 executor 为 None 时，调用方必须走 dry_run 分支，不得构造兜底执行器。
    """
    if executor is None:
        return None, True
    return executor, False


async def approve_and_push(conn, plan_date, ssh_host="root@claw.sunrong.site", executor=None):
    """批准计划并推送：1) 写 claw /root/today-plan.txt（07:00 简报引用）
    2) 推飞书「已自动定稿 + 异议批准」引导。两步失败均不阻断批准。
    12-10 补：原实现只写文件不发消息，用户夜间对计划完全不可见。
    L4 补：写文件不再在此手拼 ssh printf——收敛到 projections.push 唯一出口，
    内容由权威源（plans.approved_json）重渲染，与巡检/重建走同一条路径。
    """
    import asyncio

    # 12-17 修（fail-closed）：executor 不再有「默认真实执行」这条路。
    # 事故：test_nightly_publish.py 的 3 个 approve 测试不传 executor → 回落默认
    # _run → 真实执行 `hermes send --to feishu` → 每跑一次全量 pytest 就给用户
    # 飞书发 2 条「明日计划已批准生效」（21:58 实测复现，agent.log 有 mirror 记录）。
    # 口径统一走 resolve_executor（单一原则定义处）。
    executor, dry_run = resolve_executor(executor)

    from hub import projections

    r = approve_plan(conn, plan_date)
    duplicate = r["status"] == "already_approved"
    if duplicate:
        # 12-17 修：重复批准已批准计划时，DB 幂等但通知不幂等——今早链路验证
        # 重复调用导致飞书被轰炸多条「已批准生效」。规则：重复批准零外部副作用
        # （连投影写也跳过，内容未变），只返回 duplicate 标记。
        out = dict(r)
        out.update(notified=False, notify_error=None, duplicate=True,
                   pushed=False, push_error=None, dry_run=dry_run)
        return out
    if dry_run:
        # dry_run：只落 DB 批准，不写投影、不发通知，且不得伪装成「已投递」。
        out = dict(r)
        out.update(duplicate=False, pushed=False, push_error=None,
                   notified=False, notify_error=None, dry_run=True)
        return out
    pr = await projections.push(conn, "claw_today_plan", opts={"claw_ssh": ssh_host},
                                executor=executor, plan_date=plan_date)
    pushed = bool(pr.get("ok")) and not pr.get("skipped")
    push_error = pr.get("error")
    # 12-14 修（L5）：原为 `except Exception: pass`——批准消息发不出去时无人知晓，
    # 用户夜里看不到「计划已生效」。改为记录真实投递结果。
    notified, notify_error = False, None
    try:
        text = ("【明日计划已批准生效】\n" + r["summary"][:1600] +
                "\n（要调整直接回复修改意见；无异议则明晨 07:00 按此执行）")
        # 12-11：计划消息统一走飞书（dev 本机直发，与反思/情报/告警一致），
        # 草案推送仍在 claw 发微信——避免用户在两个渠道割裂看到计划。
        cmd2 = ["/root/.local/bin/hermes", "send", "--to", "feishu", "-q", text]
        proc2 = await asyncio.wait_for(executor(cmd2), 40)
        rc2 = getattr(proc2, "returncode", 0)
        if rc2:
            notify_error = "hermes send exit %s" % rc2
        else:
            notified = True
    except Exception as e:
        notify_error = "%s: %s" % (type(e).__name__, e)
    out: dict = dict(r)
    out["duplicate"] = False
    out["pushed"] = pushed
    out["notified"] = notified
    out["dry_run"] = dry_run
    if not pushed:
        logger.error("plan push to claw failed date=%s host=%s", plan_date, ssh_host)
    if not notified:
        logger.error("plan approved-notice failed date=%s err=%s", plan_date, notify_error)
    return out

async def push_draft_for_approval(conn, plan_date, ssh_host="root@claw.sunrong.site", executor=None):
    """严格批准制：把草案推微信请批准。不批准、不写 today-plan.txt、不改状态。"""
    import asyncio
    import json

    # 12-17 修（fail-closed）：与 approve_and_push 同口径——不传 executor = dry_run。
    # 原 `executor or _run` 会让任何不传 executor 的测试真实发飞书（与今晚 21:58
    # 复现的 approve 事故同款，只是这条路径暂时没有测试在跑所以还没炸）。
    executor, dry_run = resolve_executor(executor)
    row = conn.execute("SELECT draft_json FROM plans WHERE plan_date=?", (plan_date,)).fetchone()
    if row is None:
        return {"status": "missing"}
    if dry_run:
        # dry_run：零外部副作用，且不得伪装成已投递
        return {"status": "draft", "notified": False, "notify_error": None,
                "dry_run": True}
    summary = _summary(json.loads(row["draft_json"]), plan_date)
    text = (f"【明日计划草案·待批准 · {plan_date}】\n" + summary[:1600] +
            "\n（在飞书回复「批准明日计划」即生效；未批准则明晨 07:00 无自动计划）")
    # 12-11：由微信改飞书。飞书通道在 dev 本机可用（reflector/digest/health 均本机直发），
    # 无需再 SSH 到 claw；与反思/情报/告警同渠道，避免用户两处割裂。
    cmd = ["/root/.local/bin/hermes", "send", "--to", "feishu", "-q", text]
    # 12-14 修（L5）：原实现是 `except Exception: pass` + 无条件 return notified=True。
    # 后果：飞书发送失败时用户根本没收到草案，系统却报告「已通知」——于是没人去批准，
    # 22:15 的 publish 因 status='draft' 跳过，第二天早上用户没有计划，
    # 而整条链路上没有任何一处报错。严格批准制因此可以静默失效整晚。
    notified, notify_error = False, None
    try:
        proc = await asyncio.wait_for(executor(cmd), 40)
        rc = getattr(proc, "returncode", 0)
        if rc:
            notify_error = "hermes send exit %s" % rc
        else:
            notified = True
    except Exception as e:
        notify_error = "%s: %s" % (type(e).__name__, e)
    if not notified:
        logger.error("plan draft push failed date=%s err=%s", plan_date, notify_error)
    return {"status": "draft", "notified": notified, "notify_error": notify_error,
            "dry_run": False}


def get_plan(conn, plan_date="", limit=3):
    """读面（2026-12-11）：plan_get 后端。plan_date 指定则单日，否则最近 limit 条（≤10）。"""
    limit = max(1, min(int(limit or 1), 10))
    if plan_date:
        rows = conn.execute("SELECT * FROM plans WHERE plan_date=?", (plan_date,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM plans ORDER BY plan_date DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def plan_template(conn):
    """读面（2026-12-11）：kv_config 的 fixed_blocks 原文 + 排期约束，供集成方照抄而非猜。"""
    return {"fixed_blocks": _fixed(conn),
            "rules": {"tasks_item_keys": ["start", "title"], "no_task_after": "22:30",
                      # 12-12 采纳 Hermes 元认知提案：任务须写明不做的事（取舍清单）
                      "not_do_required": "每个任务 detail 末尾写明「不做：X」，答不出不算树干"}}
