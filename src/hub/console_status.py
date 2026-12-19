"""只读系统状态聚合 —— GET /api/v1/status（PAOS 控制台数据面）。

设计约束（p4 方案，2026-12-15 批准）：
  · 纯只读：只发 SELECT，不写任何表、不触发任何外部调用
  · 不直连 claw / game 的库：只读 hub.db 已有的 harvest 事实
  · 不返回任何密钥 / token 原文
  · 缺数据就标 unknown / stale —— 不把「没收到异常」当作「正常」
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

from hub import alerting, entropy, projections, scheduler_obs

log = logging.getLogger("hub.console_status")

CLAW_HEARTBEAT_STALE_MIN = 150  # claw_heartbeat 周期 1h；超 2.5h 判 stale
GAME_PROBE_STALE_MIN = 90  # game_probe 周期 30min；超 90min 判 stale


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(s):
    if s is None:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _age_min(ts, now):
    dt = _parse_ts(ts)
    if dt is None:
        return None
    return int((now - dt).total_seconds() // 60)


def _jload(s, default=None):
    if not s:
        return default
    try:
        return json.loads(s)
    except Exception:
        return default


def _note_excerpt(findings_json, limit=260):
    """从 findings_json 里取反思笔记摘要（兼容 dict{"note":...} 与纯文本两种历史格式）。"""
    if not findings_json:
        return ""
    try:
        obj = json.loads(findings_json)
    except Exception:
        return str(findings_json)[:limit]
    text = obj.get("note") if isinstance(obj, dict) else str(obj)
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    return text.strip()[:limit]


def _build_agents(conn, now):
    rows = conn.execute(
        "SELECT agent, checked_at, alive, detail, fail_streak FROM agent_health "
        "WHERE id IN (SELECT MAX(id) FROM agent_health GROUP BY agent)").fetchall()
    tokens = {r["agent"]: dict(r) for r in conn.execute(
        "SELECT agent, COUNT(*) calls, COALESCE(SUM(prompt_tokens+completion_tokens),0) tokens, "
        "MAX(called_at) last_call "
        "FROM model_calls WHERE called_at >= ? GROUP BY agent",
        (_iso(now - timedelta(days=7)),))}
    agents = []
    for r in rows:
        detail = _jload(r["detail"], {})
        age = _age_min(r["checked_at"], now)
        if not r["alive"]:
            status = "offline"
        elif age is not None and age > CLAW_HEARTBEAT_STALE_MIN:
            status = "stale"
        elif (r["fail_streak"] or 0) > 0:
            status = "degraded"
        else:
            status = "healthy"
        t = tokens.get("hermes_" + r["agent"], tokens.get(r["agent"], {}))
        agents.append({
            "name": "hermes-" + r["agent"],
            "role": "日常助理（gateway）" if r["agent"] == "dev" else "反思 Agent",
            "status": status,
            "alive": bool(r["alive"]),
            "checked_at": r["checked_at"],
            "age_minutes": age,
            "fail_streak": r["fail_streak"] or 0,
            "source": "agent_health 心跳",
            "hermes": detail if isinstance(detail, dict) else {},
            "calls_7d": t.get("calls", 0),
            "tokens_7d": t.get("tokens", 0),
            "last_call_at": t.get("last_call"),
        })
    # 无心跳探针的运行时：只报活动证据，不伪造绿灯
    have = {a["name"] for a in agents}
    for name, key in (("hermes-dev", "hermes_dev"), ("hermes-claw", "hermes_claw")):
        if name in have:
            continue
        span_row = conn.execute(
            "SELECT MAX(called_at) last_call FROM model_calls WHERE agent=?", (key,)).fetchone()
        t = tokens.get(key, {})
        agents.append({
            "name": name,
            "role": "日常助理（gateway）" if name == "hermes-dev" else "反思 Agent",
            "status": "unknown",
            "alive": None,
            "checked_at": None,
            "age_minutes": None,
            "fail_streak": 0,
            "source": "无心跳探针（活动证据来自 model_calls）",
            "hermes": {},
            "last_call_at": span_row["last_call"] if span_row else None,
            "calls_7d": t.get("calls", 0),
            "tokens_7d": t.get("tokens", 0),
        })
    return agents


def _build_jobs(conn, scheduler=None):
    states = [dict(r) for r in scheduler_obs.snapshot(conn)]
    next_runs = {}
    if scheduler is not None:
        try:
            for j in scheduler.get_jobs():
                next_runs[j.id] = str(j.next_run_time) if j.next_run_time else None
        except Exception:
            log.exception("console_status: 读取 scheduler next_run 失败，next_run 留空")
    for s in states:
        s["next_run"] = next_runs.get(s["job_id"])
    recent = [dict(r) for r in conn.execute(
        "SELECT job_id, started_at, finished_at, status, duration_ms, error "
        "FROM scheduler_job_runs ORDER BY id DESC LIMIT 25")]
    failing = [s["job_id"] for s in states
               if (s.get("consecutive_failures") or 0) > 0 or (s.get("missed_runs") or 0) > 0]
    return {
        "states": states,
        "recent_runs": recent,
        "total_jobs": len(states),
        "failing": failing,
        "active_runs_24h": conn.execute(
            "SELECT COUNT(*) FROM scheduler_job_runs WHERE started_at >= ?",
            (_iso(_now() - timedelta(hours=24)),)).fetchone()[0],
    }


def _build_infrastructure(conn, agents, now):
    claw = next((a for a in agents if a["name"] == "hermes-claw" and a.get("checked_at")), None)

    # game 主机探针（host_probes，由 game_probe 作业写入；无记录保持 unknown）
    grow = conn.execute(
        "SELECT checked_at, alive, detail, fail_streak FROM host_probes "
        "WHERE host='game' ORDER BY id DESC LIMIT 1").fetchone()
    game_status = "unknown"
    game_evidence = "未采集（无探针）；不伪造状态"
    game_checked = None
    if grow is not None:
        gd = _jload(grow["detail"], {}) or {}
        gage = _age_min(grow["checked_at"], now)
        game_checked = grow["checked_at"]
        if not grow["alive"]:
            game_status = "offline"
            game_evidence = "探测失败：%s" % (gd.get("reason") or gd.get("error") or "未知")
        elif gage is not None and gage > GAME_PROBE_STALE_MIN:
            game_status = "stale"
            game_evidence = "探针已过期（最后检测 %s）" % grow["checked_at"]
        elif not gd.get("repo_exists", True) or (grow["fail_streak"] or 0) > 0:
            game_status = "degraded"
            game_evidence = "SSH 可达但 Vault 仓库异常（repo_exists=%s，fail_streak=%s）" % (
                gd.get("repo_exists"), grow["fail_streak"] or 0)
        else:
            game_status = "healthy"
            dirty = gd.get("dirty")
            game_evidence = (
                "SSH 可达；Vault(mybrain) 工作区%s，HEAD %s（最近提交 %s），"
                "相对 origin ahead %s / behind %s，最近 fetch %s" % (
                    "干净" if dirty == 0 else " %s 处未提交" % dirty,
                    gd.get("head", "?"), gd.get("last_commit_at", "?"),
                    gd.get("ahead", "?"), gd.get("behind", "?"),
                    gd.get("fetch_at", "?")))

    servers = [
        {"name": "dev", "role": "Hub + Hermes Dev + SQLite", "status": "healthy",
         "evidence": "本状态请求即由 hub 进程响应（服务自证）", "checked_at": _iso(now)},
        {"name": "claw", "role": "Hermes Claw 反思",
         "status": claw["status"] if claw else "unknown",
         "evidence": (f"心跳 checked_at={claw['checked_at']}, fail_streak={claw['fail_streak']}"
                      if claw else "无心跳记录"),
         "checked_at": claw["checked_at"] if claw else None},
        {"name": "game", "role": "Vault(mybrain) + 博客仓库", "status": game_status,
         "evidence": game_evidence, "checked_at": game_checked},
        {"name": "ai", "role": "shadowsocks 代理（不在 PAOS 主链路）", "status": "unknown",
         "evidence": "未采集；仅代理角色，不参与 PAOS 数据链路", "checked_at": None},
    ]

    # 依赖链路：证据取真实数据（不再只写「看哪个字段」的静态文案）
    links = []
    hrow = conn.execute(
        "SELECT started_at FROM scheduler_job_runs WHERE job_id='harvest_claw' "
        "AND status='ok' ORDER BY id DESC LIMIT 1").fetchone()
    if hrow:
        hage = _age_min(hrow["started_at"], now)
        hst = "healthy" if (hage is not None and hage <= 45) else "stale"
        hev = "最近成功 %s（%s 分钟前，15 分钟一跑）" % (hrow["started_at"], hage)
        hlast = hrow["started_at"]
    else:
        hst, hev, hlast = "unknown", "scheduler_job_runs 无 harvest_claw 成功记录", None
    links.append({
        "from": "hub@dev", "to": "hermes@claw",
        "mode": "hub 主动 SSH pull（harvest_claw，非隧道）",
        "status": hst, "evidence": hev, "last_success_at": hlast,
    })
    if grow is not None:
        links.append({
            "from": "hub@dev", "to": "game:mybrain",
            "mode": "hub 主动 SSH 探针（game_probe，只读 git 状态）",
            "status": game_status,
            "evidence": "最近探测 %s（%s 分钟前）" % (
                grow["checked_at"], _age_min(grow["checked_at"], now)),
            "last_success_at": grow["checked_at"] if grow["alive"] else None,
        })
    return {"servers": servers, "links": links}


def _build_eval(conn):
    by_status = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, COUNT(*) n FROM eval_runs GROUP BY status")}
    recent = [dict(r) for r in conn.execute(
        "SELECT id, batch_id, agent, model, prompt_version, status, latency_ms, created_at "
        "FROM eval_runs ORDER BY id DESC LIMIT 12")]
    by_agent_model = [dict(r) for r in conn.execute(
        "SELECT agent, model, COUNT(*) n, "
        "SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) ok "
        "FROM eval_runs GROUP BY agent, model ORDER BY n DESC")]
    scores = conn.execute(
        "SELECT COUNT(*) n, AVG(score) avg FROM eval_scores").fetchone()
    by_criterion = [dict(r) for r in conn.execute(
        "SELECT criterion, COUNT(*) n, ROUND(AVG(score),2) avg FROM eval_scores "
        "GROUP BY criterion ORDER BY n DESC LIMIT 10")]
    return {"runs_total": sum(by_status.values()), "by_status": by_status,
            "recent": recent, "by_agent_model": by_agent_model,
            "scores": {"total": scores["n"], "avg": round(scores["avg"], 3) if scores["avg"] is not None else None},
            "by_criterion": by_criterion}


def _build_reflections(conn):
    rows = conn.execute(
        "SELECT id, period, findings_json, proposals_json, status, created_at "
        "FROM reflections ORDER BY id DESC LIMIT 8").fetchall()
    recent = []
    all_props = []
    for r in rows:
        props = _jload(r["proposals_json"], []) or []
        recent.append({
            "id": r["id"], "period": r["period"], "created_at": r["created_at"],
            "kind": (r["period"] or "").split(":")[0],
            "note_excerpt": _note_excerpt(r["findings_json"]),
            "proposals": len(props),
        })
    for r in conn.execute(
            "SELECT period, proposals_json FROM reflections "
            "WHERE proposals_json IS NOT NULL AND proposals_json != '' ORDER BY id DESC LIMIT 20"):
        for p in _jload(r["proposals_json"], []) or []:
            all_props.append({
                "period": r["period"], "id": p.get("id"), "text": p.get("text", ""),
                "status": p.get("status", "pending"),
                "decided_at": p.get("decided_at"),
            })
    counts = {"pending": 0, "approved": 0, "rejected": 0,
              "implemented": 0, "verified": 0}
    for p in all_props:
        if p["status"] in counts:
            counts[p["status"]] += 1
    total = len(all_props)
    approved_total = counts["approved"] + counts["implemented"] + counts["verified"]
    implemented_total = counts["implemented"] + counts["verified"]
    metrics = {
        "total": total,
        "decided": approved_total + counts["rejected"],
        "approved_total": approved_total,
        "implemented_total": implemented_total,
        "verified_total": counts["verified"],
        # 闭环三段转化：批准率 → 实施率 → 验证率（分母为 0 给 None，不伪造 0%）
        "approve_rate": round(approved_total / total, 3) if total else None,
        "implement_rate": (round(implemented_total / approved_total, 3)
                           if approved_total else None),
        "verify_rate": (round(counts["verified"] / implemented_total, 3)
                        if implemented_total else None),
    }
    return {"recent": recent, "all": all_props, **counts, "metrics": metrics}


def _build_entropy(conn):
    try:
        stats = entropy.entropy_stats(conn)
    except Exception as e:  # 面板不能因单模块异常整体 500
        stats = {"error": str(e)}
    try:
        trend = entropy.entropy_trend(conn, weeks=4)
    except Exception as e:
        trend = {"error": str(e)}
    return {"stats": stats, "trend": trend}


def _build_cost(conn, now):
    since = _iso(now - timedelta(days=7))
    agg = conn.execute(
        "SELECT COUNT(*) calls, COALESCE(SUM(prompt_tokens),0) prompt, "
        "COALESCE(SUM(completion_tokens),0) completion, "
        "COALESCE(SUM(cache_read_tokens),0) cache_read, "
        "MAX(called_at) last_call, MAX(harvested_at) last_harvest "
        "FROM model_calls WHERE called_at >= ?", (since,)).fetchone()
    by_agent = [dict(r) for r in conn.execute(
        "SELECT agent, COUNT(*) calls, "
        "COALESCE(SUM(prompt_tokens+completion_tokens),0) tokens "
        "FROM model_calls WHERE called_at >= ? GROUP BY agent ORDER BY tokens DESC",
        (since,))]
    by_day = [dict(r) for r in conn.execute(
        "SELECT substr(called_at,1,10) date, COUNT(*) calls, "
        "COALESCE(SUM(prompt_tokens+completion_tokens),0) tokens "
        "FROM model_calls WHERE called_at >= ? GROUP BY date ORDER BY date", (since,))]
    # 12-17：历史行 cost_status 为 NULL（migration 008 前的老数据），归并进 unknown，
    # 面板不再暴露裸 "null" 键。
    cost_status = {r[0]: r[1] for r in conn.execute(
        "SELECT COALESCE(cost_status, 'unknown'), COUNT(*) FROM model_calls "
        "GROUP BY COALESCE(cost_status, 'unknown')")}
    return {
        "window_days": 7,
        "calls": agg["calls"], "prompt_tokens": agg["prompt"],
        "completion_tokens": agg["completion"], "cache_read_tokens": agg["cache_read"],
        "total_tokens": agg["prompt"] + agg["completion"],
        "by_agent": by_agent, "by_day": by_day,
        "cost_status": cost_status,
        "cost_unknown_calls": sum(v for k, v in cost_status.items() if k == "unknown"),
        "last_call_at": agg["last_call"], "last_harvest_at": agg["last_harvest"],
        "note": "成本未采集（上游 hermes 无价格表）：cost_status=unknown 的调用只计 token，"
                "不显示金额、不伪造",
    }


def _build_timeline(conn):
    events = []

    def add(ts, typ, title, status="info", detail=None):
        if ts:
            events.append({"ts": str(ts), "type": typ, "title": title,
                           "status": status, "detail": detail})

    for r in conn.execute(
            "SELECT job_id, started_at, status, duration_ms, error "
            "FROM scheduler_job_runs ORDER BY id DESC LIMIT 30"):
        add(r["started_at"], "job",
            f"{r['job_id']} · {'成功' if r['status'] == 'ok' else '失败'}",
            "ok" if r["status"] == "ok" else "error",
            f"{r['duration_ms']}ms" + (f" · {r['error']}" if r["error"] else ""))
    for r in conn.execute(
            "SELECT start_ts, name, agent_name, status FROM spans ORDER BY id DESC LIMIT 25"):
        add(r["start_ts"], "trace", f"{r['name']} · {r['agent_name'] or '-'}",
            "ok" if r["status"] == "ok" else "error")
    for r in conn.execute(
            "SELECT created_at, level, title, delivered FROM alert_log ORDER BY id DESC LIMIT 10"):
        add(r["created_at"], "alert", r["title"],
            "ok" if r["delivered"] else "error", f"level={r['level']}")
    for r in conn.execute(
            "SELECT period, created_at FROM reflections ORDER BY id DESC LIMIT 8"):
        add(r["created_at"], "reflection", f"反思落库 · {r['period']}", "info")
    for r in conn.execute(
            "SELECT batch_id, agent, model, status, created_at FROM eval_runs "
            "ORDER BY id DESC LIMIT 8"):
        add(r["created_at"], "eval",
            f"eval {r['batch_id'] or '-'} · {r['agent']} · {r['model']}",
            "ok" if r["status"] == "ok" else "error")
    for r in conn.execute(
            "SELECT plan_date, approved_at FROM plans WHERE approved_at IS NOT NULL "
            "ORDER BY approved_at DESC LIMIT 5"):
        add(r["approved_at"], "plan", f"计划批准 · {r['plan_date']}", "ok")

    def key(e):
        dt = _parse_ts(e["ts"])
        return dt or datetime.min.replace(tzinfo=timezone.utc)

    events.sort(key=key, reverse=True)
    return events[:120]


def build_status(conn, scheduler=None):
    now = _now()
    agents = _build_agents(conn, now)
    jobs = _build_jobs(conn, scheduler)
    infra = _build_infrastructure(conn, agents, now)
    ev = _build_eval(conn)
    ref = _build_reflections(conn)
    ent = _build_entropy(conn)
    cost = _build_cost(conn, now)
    tl = _build_timeline(conn)

    try:
        alert_stats = alerting.stats(conn, since_hours=168)
        alerts_undelivered = alerting.undelivered(conn, since_hours=168, limit=5)
    except Exception:
        log.exception("console_status: 读取 alerting 统计失败，告警面板降级为空")
        alert_stats, alerts_undelivered = {}, []
    try:
        proj = projections.state(conn)
    except Exception:
        log.exception("console_status: 读取投影台账失败，投影面板降级为空")
        proj = []
    try:
        from hub import engineering
        doc_health = engineering.latest(conn)
    except Exception:
        log.exception("console_status: 读取工程文档健康失败，降级为空")
        doc_health = None

    problems = []
    for a in agents:
        if a["status"] in ("offline", "stale", "degraded"):
            problems.append(f"agent {a['name']} {a['status']}")
    if jobs["failing"]:
        problems.append("jobs failing: " + ",".join(jobs["failing"]))
    if alerts_undelivered:
        problems.append(f"{len(alerts_undelivered)} 条告警未送达")
    if any(p for p in proj if p.get("drift")):
        problems.append("投影漂移")
    if doc_health and doc_health.get("status") == "fail":
        problems.append("工程文档健康检查失败（%d 项 high/critical）" % sum(
            1 for f in (doc_health.get("findings") or [])
            if f.get("severity") in ("critical", "high")))
    if not agents and not jobs["states"]:
        overall = "unknown"
    elif problems:
        overall = "degraded"
    else:
        overall = "healthy"

    return {
        "generated_at": _iso(now),
        "overview": {
            "status": overall,
            "problems": problems,
            "agents_total": len(agents),
            "agents_unhealthy": sum(1 for a in agents if a["status"] != "healthy" and a["status"] != "unknown"),
            "jobs_total": jobs["total_jobs"],
            "jobs_failing": len(jobs["failing"]),
            "eval_runs_total": ev["runs_total"],
            "pending_proposals": ref["pending"],
            "alerts": alert_stats,
            "alerts_undelivered": alerts_undelivered,
            "projections": proj,
            "harvest": {
                "calls_7d": cost["calls"],
                "last_call_at": cost["last_call_at"],
                "last_harvest_at": cost["last_harvest_at"],
            },
            "last_reflection_at": ref["recent"][0]["created_at"] if ref["recent"] else None,
            "entropy_e_net": (ent["stats"] or {}).get("e_net"),
        },
        "agents": agents,
        "jobs": jobs,
        "infrastructure": infra,
        "eval": ev,
        "reflections": ref,
        "entropy": ent,
        "cost": cost,
        "timeline": tl,
    }
