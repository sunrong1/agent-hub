"""E1 熵审计指标（EGP §7）：从 hub.db 确定性统计，不依赖模型。

四个有数据源的指标：
- 熵债台账状态分布与 E_net = 近N天新增 − 近N天解决
- 自动化失败率（scheduler_job_runs，status != 'ok' 计失败）
- 积压 plans（创建超过 N 天仍是 draft）
其余指标（无关上下文比例等）暂无数据源，观察，不做。
"""
import json
from datetime import datetime, timedelta, timezone

# 12-17：implemented/verified 是批准后的闭环推进，同属"已解决"（不应让 E_net 反弹）
RESOLVED = ("approved", "rejected", "implemented", "verified")


def entropy_stats(conn, days=7):
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    by_status = {"pending": 0, "approved": 0, "rejected": 0,
                 "implemented": 0, "verified": 0}
    entropy_new = 0
    entropy_resolved = 0
    rows = conn.execute(
        "SELECT created_at, proposals_json FROM reflections").fetchall()
    for created, pj in rows:
        if not pj:
            continue
        try:
            data = json.loads(pj)
        except (ValueError, TypeError):
            continue
        if created and created >= since:
            entropy_new += len(data)
        for p in data:
            st = p.get("status", "pending")
            by_status[st] = by_status.get(st, 0) + 1
            if st in RESOLVED and (p.get("decided_at") or "") >= since:
                entropy_resolved += 1

    total = conn.execute(
        "SELECT COUNT(*) FROM scheduler_job_runs WHERE started_at>=?",
        (since,)).fetchone()[0]
    fails = conn.execute(
        "SELECT COUNT(*) FROM scheduler_job_runs WHERE started_at>=? "
        "AND status!='ok'", (since,)).fetchone()[0]
    stale = conn.execute(
        "SELECT COUNT(*) FROM plans WHERE status='draft' AND created_at<?",
        (since,)).fetchone()[0]

    return {
        "proposals": by_status,
        "entropy_new": entropy_new,
        "entropy_resolved": entropy_resolved,
        "e_net": entropy_new - entropy_resolved,
        "scheduler": {"total": total, "failures": fails,
                      "failure_rate": (fails / total) if total else 0.0},
        "plans_stale": stale,
        "window_days": days,
    }


def _week_label(iso_ts):
    if not iso_ts:
        return None
    try:
        d = datetime.strptime(iso_ts[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    y, w, _ = d.isocalendar()
    return "%d-W%02d" % (y, w)


def entropy_trend(conn, weeks=4):
    """按 ISO 周切片的历史 E_net 趋势（不建表，扫描台账即时聚合）。

    新增按所属反思 created_at 归属周；解决按 decided_at 归属周。
    只统计最近 weeks 周（含本周），窗口外数据不计。
    """
    today = datetime.now(timezone.utc).date()
    monday = today - timedelta(days=today.weekday())
    window = {}
    for i in range(weeks - 1, -1, -1):
        ws = monday - timedelta(weeks=i)
        y, w, _ = ws.isocalendar()
        label = "%d-W%02d" % (y, w)
        window[label] = {"week": label, "entropy_new": 0,
                         "entropy_resolved": 0, "e_net": 0}
    rows = conn.execute(
        "SELECT created_at, proposals_json FROM reflections").fetchall()
    for created, pj in rows:
        if not pj:
            continue
        try:
            data = json.loads(pj)
        except (ValueError, TypeError):
            continue
        wk = _week_label(created)
        if wk in window:
            window[wk]["entropy_new"] += len(data)
        for p in data:
            if p.get("status") in RESOLVED:
                wk2 = _week_label(p.get("decided_at"))
                if wk2 in window:
                    window[wk2]["entropy_resolved"] += 1
    out = [window[k] for k in sorted(window)]
    for row in out:
        row["e_net"] = row["entropy_new"] - row["entropy_resolved"]
    return out


def format_section(stats):
    """确定性熵审计小节：数字全部来自 entropy_stats，模型不得改写。"""
    sched = stats["scheduler"]
    rate = "%.1f%%" % (sched["failure_rate"] * 100)
    trend = "治理负担在积累,需查根因" if stats["e_net"] > 0 else (
        "净下降" if stats["e_net"] < 0 else "持平")
    return (
        "\n\n## 熵审计（自动统计,非模型生成）\n"
        "- 熵债净变化 E_net(近%d天) = 新增 %d − 解决 %d = **%+d**（%s）\n"
        "- 熵债台账: pending %d / approved %d / rejected %d\n"
        "- 自动化失败率(近%d天): %d/%d = %s\n"
        "- 积压 plans(创建超%d天未批准): %d\n"
        % (stats["window_days"], stats["entropy_new"], stats["entropy_resolved"],
           stats["e_net"], trend,
           stats["proposals"]["pending"], stats["proposals"]["approved"],
           stats["proposals"]["rejected"],
           stats["window_days"], sched["failures"], sched["total"], rate,
           stats["window_days"], stats["plans_stale"]))
