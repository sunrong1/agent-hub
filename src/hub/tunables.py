"""P1 受控自改进：可调策略参数白名单 + 变更台账 + 护栏。

定位（对应 12-17 P1 方案「bounded / gated RSI」）：
  不做「LLM 递归改自己代码」，把闭环收敛在**白名单策略参数**上：
    propose（自动做历史回放 shadow + 基线快照）→ approve(人) → 生效(kv_config)
      → auto_guard 运行期观测 → 恶化自动回滚 / 人工一键回滚
  每次变更写 tunable_changes 台账（old/new/理由/快照/时间戳），可审计、可回滚。
  红线：不碰代码、不碰调度器、不碰契约表；预算：每 7 天 ≤ BUDGET_PER_WEEK 次生效变更。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

log = logging.getLogger("hub.tunables")

BUDGET_PER_WEEK = 3          # 护栏：每 7 天最多几次「生效」变更
AUTO_GUARD_MIN_AGE_HOURS = 24  # 生效满多久才参与自动回滚判定（避开冷启动噪声）
AUTO_GUARD_MIN_RUNS = 20       # 生效后作业运行样本下限
AUTO_GUARD_FAIL_RATE_DELTA = 0.15  # 失败率相对基线恶化超过该值 → 自动回滚
KV_PREFIX = "tunable:"


@dataclass(frozen=True)
class Tunable:
    name: str
    default: int
    lo: int
    hi: int
    unit: str
    description: str
    env_opt: str = ""   # 对应 opts/环境变量里的键（未动态设置时的回退来源）


# 白名单：只有这里登记的参数允许被动态调整。新增参数必须同时接上读取点。
CATALOG: dict[str, Tunable] = {
    "cost_guard.max_rows": Tunable(
        "cost_guard.max_rows", 8, 1, 100, "行/窗口",
        "成本护栏窗口内新增 model_calls 行数上限", "cost_guard_max_rows"),
    "cost_guard.max_cache_read": Tunable(
        "cost_guard.max_cache_read", 5_000_000, 100_000, 100_000_000, "token/窗口",
        "成本护栏窗口内 cache_read token 上限", "cost_guard_max_cache_read"),
    "cost_guard.cooldown_s": Tunable(
        "cost_guard.cooldown_s", 3600, 60, 86400, "秒",
        "成本护栏告警冷却（防重复推送）", "cost_guard_cooldown_s"),
    "reflector.push_summary_chars": Tunable(
        "reflector.push_summary_chars", 4000, 500, 8000, "字符",
        "反思推送里摘要正文截断上限（提案章节不受影响）"),
}

_REPLAYABLE = ("cost_guard.max_rows", "cost_guard.max_cache_read")


def _now_iso(dt=None):
    return (dt or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _kv_get(conn, key):
    row = conn.execute("SELECT value FROM kv_config WHERE key=?", (key,)).fetchone()
    return None if row is None else row[0]


def _kv_set(conn, name, value, now=None):
    conn.execute(
        "INSERT OR REPLACE INTO kv_config(key, value, updated_at) VALUES(?,?,?)",
        (KV_PREFIX + name, str(value), _now_iso(now)))


def get(conn, name, fallback=None):
    """当前生效值：kv_config['tunable:<name>'] 优先 → fallback → 目录默认值。

    非法/越界的 kv 值不回退到原值，而是回退到 fallback/default 并告警（留痕不静默）。
    """
    spec = CATALOG.get(name)
    if spec is None:
        raise ValueError("unknown tunable: %s" % name)
    raw = _kv_get(conn, KV_PREFIX + name)
    if raw is not None:
        try:
            val = int(raw)
        except (TypeError, ValueError):
            log.warning("tunable %s 的非数字值 %r 被忽略，回退默认", name, raw)
        else:
            if spec.lo <= val <= spec.hi:
                return val
            log.warning("tunable %s=%s 越界 [%d,%d]，回退默认", name, val,
                        spec.lo, spec.hi)
    if fallback is not None:
        try:
            return int(fallback)
        except (TypeError, ValueError):
            log.warning("tunable %s 的 fallback %r 非数字，忽略", name, fallback)
    return spec.default


def replay_shadow(conn, name, old_value, new_value, *, days=7, minutes=15, now=None):
    """Shadow 回放：用最近 days 天真实 model_calls 按 minutes 分桶，重算新旧阈值命中数。

    纯离线计算，不触发任何生产动作。只对「窗口阈值」类参数可回放；
    其余参数返回 replayable=False，审批时只参考基线快照。
    """
    spec = CATALOG.get(name)
    if spec is None:
        raise ValueError("unknown tunable: %s" % name)
    if name not in _REPLAYABLE:
        return {"replayable": False,
                "note": "%s 无历史回放口径，审批时仅参考基线快照" % name}
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        "SELECT called_at, cache_read_tokens FROM model_calls WHERE called_at>=?",
        (since,)).fetchall()
    buckets: dict = {}
    for r in rows:
        try:
            t = datetime.strptime((r["called_at"] or "")[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            log.warning("replay_shadow: 跳过无法解析的 called_at=%r", r["called_at"])
            continue
        b = t.replace(minute=(t.minute // minutes) * minutes, second=0, microsecond=0)
        n, cr = buckets.get(b, (0, 0))
        buckets[b] = (n + 1, cr + int(r["cache_read_tokens"] or 0))
    key = "cost_guard.max_rows"
    vals = [n if name == key else cr for n, cr in buckets.values()]
    old_breaches = sum(1 for v in vals if v > int(old_value))
    new_breaches = sum(1 for v in vals if v > int(new_value))
    return {"replayable": True, "window_minutes": minutes, "days": days,
            "buckets": len(vals), "old_breaches": old_breaches,
            "new_breaches": new_breaches, "delta": new_breaches - old_breaches}


def snapshot(conn, now=None):
    """变更前后对比用的运行快照（熵账 + 调度失败率 + 积压）。"""
    from hub import entropy
    es = entropy.entropy_stats(conn, days=7)
    return {"e_net": es["e_net"],
            "job_failure_rate": round(es["scheduler"]["failure_rate"], 4),
            "scheduler_runs": es["scheduler"]["total"],
            "plans_stale": es["plans_stale"],
            "taken_at": _now_iso(now)}


def _row_to_dict(r):
    d = dict(r)
    for k in ("shadow_json", "baseline_json", "post_json"):
        if k in d:
            v = d.get(k)
            if v:
                try:
                    d[k[:-5]] = json.loads(v)
                except (ValueError, TypeError):
                    log.warning("tunable_changes#%s 的 %s 解析失败", d.get("id"), k)
                    d[k[:-5]] = None
            else:
                d[k[:-5]] = None
    return d


def get_change(conn, change_id):
    r = conn.execute("SELECT * FROM tunable_changes WHERE id=?", (change_id,)).fetchone()
    if r is None:
        raise ValueError("change not found: %s" % change_id)
    return _row_to_dict(r)


def list_changes(conn, limit=50):
    rows = conn.execute(
        "SELECT * FROM tunable_changes ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [_row_to_dict(r) for r in rows]


def catalog(conn, opts=None):
    """白名单目录 + 当前生效值（给控制台/API）。"""
    opts = opts or {}
    out = []
    for name, spec in CATALOG.items():
        fb = opts.get(spec.env_opt) if spec.env_opt else None
        out.append({"name": name, "value": get(conn, name, fb),
                    "default": spec.default, "lo": spec.lo, "hi": spec.hi,
                    "unit": spec.unit, "description": spec.description,
                    "opt": spec.env_opt or None})
    return out


def _budget_used(conn, now=None):
    since = _now_iso((now or datetime.now(timezone.utc)) - timedelta(days=7))
    return conn.execute(
        "SELECT COUNT(*) FROM tunable_changes WHERE status IN ('active','rolled_back') "
        "AND applied_at>=?", (since,)).fetchone()[0]


def propose(conn, name, new_value, reason="", *, proposed_by="user", now=None):
    """提出一条参数变更（不生效）：白名单/范围/预算/去重校验 + shadow 回放 + 基线快照。"""
    if name not in CATALOG:
        raise ValueError("unknown tunable: %s" % name)
    spec = CATALOG[name]
    try:
        new_val = int(new_value)
    except (TypeError, ValueError):
        raise ValueError("tunable %s 需要整数值" % name)
    if not (spec.lo <= new_val <= spec.hi):
        raise ValueError("tunable %s=%s 越界 [%d, %d]" % (name, new_val, spec.lo, spec.hi))
    if not (reason or "").strip():
        raise ValueError("reason required")
    cur = get(conn, name)
    if new_val == cur:
        raise ValueError("no-op: %s 已是 %d" % (name, cur))
    dup = conn.execute(
        "SELECT id FROM tunable_changes WHERE name=? AND status='proposed'",
        (name,)).fetchone()
    if dup is not None:
        raise ValueError("已有待审批变更 #%d（%s）" % (dup["id"], name))
    used = _budget_used(conn, now)
    if used >= BUDGET_PER_WEEK:
        raise ValueError("预算超限：近 7 天已生效 %d 次（上限 %d）"
                         % (used, BUDGET_PER_WEEK))
    shadow = replay_shadow(conn, name, cur, new_val, now=now)
    base = snapshot(conn, now)
    cur_ = conn.execute(
        "INSERT INTO tunable_changes(name,old_value,new_value,status,reason,proposed_by,"
        "proposed_at,shadow_json,baseline_json) VALUES(?,?,?,?,?,?,?,?,?)",
        (name, str(cur), str(new_val), "proposed", reason.strip(), proposed_by,
         _now_iso(now), json.dumps(shadow, ensure_ascii=False),
         json.dumps(base, ensure_ascii=False)))
    conn.commit()
    return get_change(conn, cur_.lastrowid)


def approve(conn, change_id, *, actor="user", now=None):
    """批准并立即生效（写 kv_config）。"""
    ch = get_change(conn, change_id)
    if ch["status"] != "proposed":
        raise ValueError("invalid transition: #%d 当前 %s，不可批准"
                         % (change_id, ch["status"]))
    name = ch["name"]
    spec = CATALOG.get(name)
    if spec is None:
        raise ValueError("unknown tunable: %s" % name)
    val = int(ch["new_value"])
    if not (spec.lo <= val <= spec.hi):
        raise ValueError("tunable %s=%s 越界 [%d, %d]" % (name, val, spec.lo, spec.hi))
    if _budget_used(conn, now) >= BUDGET_PER_WEEK:
        raise ValueError("预算超限：近 7 天已生效次数已达上限 %d" % BUDGET_PER_WEEK)
    ts = _now_iso(now)
    _kv_set(conn, name, val, now)
    conn.execute(
        "UPDATE tunable_changes SET status='active', decided_at=?, decided_by=?, "
        "applied_at=? WHERE id=?", (ts, actor, ts, change_id))
    conn.commit()
    return get_change(conn, change_id)


def reject(conn, change_id, *, actor="user", reason="", now=None):
    """驳回变更（12-17 门禁口径：驳回必须给理由）。"""
    ch = get_change(conn, change_id)
    if ch["status"] != "proposed":
        raise ValueError("invalid transition: #%d 当前 %s，不可驳回"
                         % (change_id, ch["status"]))
    if not (reason or "").strip():
        raise ValueError("reason required")
    conn.execute(
        "UPDATE tunable_changes SET status='rejected', decided_at=?, decided_by=?, "
        "decision_note=? WHERE id=?",
        (_now_iso(now), actor, reason.strip(), change_id))
    conn.commit()
    return get_change(conn, change_id)


def rollback(conn, change_id, *, actor="user", reason="", now=None):
    """一键回滚：把参数写回 old_value，落回滚原因 + 生效后快照。"""
    ch = get_change(conn, change_id)
    if ch["status"] != "active":
        raise ValueError("invalid transition: #%d 当前 %s，只有 active 可回滚"
                         % (change_id, ch["status"]))
    if not (reason or "").strip():
        raise ValueError("reason required")
    name = ch["name"]
    if name not in CATALOG:
        raise ValueError("unknown tunable: %s" % name)
    _kv_set(conn, name, int(ch["old_value"]), now)
    post = snapshot(conn, now)
    conn.execute(
        "UPDATE tunable_changes SET status='rolled_back', rolled_back_at=?, "
        "rollback_reason=?, post_json=? WHERE id=?",
        (_now_iso(now), reason.strip(), json.dumps(post, ensure_ascii=False),
         change_id))
    conn.commit()
    return get_change(conn, change_id)


def auto_guard(conn, *, now=None, min_age_hours=AUTO_GUARD_MIN_AGE_HOURS):
    """运行期护栏：active 变更生效 ≥min_age_hours 后，若生效以来作业失败率
    较基线恶化超阈值（且样本足够）→ 自动回滚。返回被回滚的变更列表（调用方负责告警）。"""
    now = now or datetime.now(timezone.utc)
    cutoff = _now_iso(now - timedelta(hours=min_age_hours))
    rows = conn.execute(
        "SELECT * FROM tunable_changes WHERE status='active' AND applied_at<=?",
        (cutoff,)).fetchall()
    out = []
    for r in rows:
        try:
            base = json.loads(r["baseline_json"] or "{}")
        except (ValueError, TypeError):
            log.warning("tunable_changes#%s baseline_json 解析失败，跳过自动判定", r["id"])
            continue
        base_rate = float(base.get("job_failure_rate") or 0.0)
        agg = conn.execute(
            "SELECT COUNT(*) total, "
            "SUM(CASE WHEN status!='ok' THEN 1 ELSE 0 END) fails "
            "FROM scheduler_job_runs WHERE started_at>=? AND started_at<=?",
            (r["applied_at"], _now_iso(now))).fetchone()
        total = agg["total"] or 0
        fails = agg["fails"] or 0
        if total < AUTO_GUARD_MIN_RUNS:
            continue
        rate = fails / total
        if rate > base_rate + AUTO_GUARD_FAIL_RATE_DELTA:
            reason = ("auto_guard: 生效后作业失败率 %.1f%%（%d/%d）较基线 %.1f%% 恶化 > %.0f%%"
                      % (rate * 100, fails, total, base_rate * 100,
                         AUTO_GUARD_FAIL_RATE_DELTA * 100))
            try:
                ch = rollback(conn, r["id"], actor="auto_guard", reason=reason, now=now)
            except ValueError:
                log.exception("tunable_changes#%s 自动回滚失败", r["id"])
                continue
            log.warning("tunable 自动回滚 #%s: %s", r["id"], reason)
            out.append(ch)
    return out
