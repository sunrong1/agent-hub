"""P2-4 反思提案闭环：结构化抽取 + 批准/否决台账。

设计：提案在反思笔记的「改进提案」章节，抽取为 [{id,text,status,...}] 存
reflections.proposals_json。批准/否决只改 status，带时间戳台账。重跑反思时按
id 合并——已决定的提案保留其 status/时间戳，不让新一轮反思冲掉人的决策。

单一事实源：proposals_json 是提案的唯一存储，不另建表。
"""
import json
import re
from datetime import datetime, timezone

VALID_DECISIONS = ("approved", "rejected")
# 12-17：生命周期后半段——批准之后的落地与验证，让"改进闭环"可度量
VALID_PROGRESS = ("implemented", "verified")
VALID_STATUSES = ("pending",) + VALID_DECISIONS + VALID_PROGRESS
# 12-17 C：rejected 必须带理由（strip 后 ≥10 字）。12-16 三条 rejected 全是
# note=null，反思官下轮读不到「为什么被拒」，只会换个说法继续提同类提案。
MIN_REJECT_NOTE_CHARS = 10
# 12-17 D：reflections.status 派生值（替代一律 new 造成的 console 误读）
REFLECTION_STATUSES = ("new", "partially_reviewed", "reviewed")

# 章节标题：## 改进提案 / 改进提案(≤3条) / 三、改进提案 等
_SECTION_RE = re.compile(r"^\s*(?:#{1,4}\s*)?(?:[一二三四五六七八九十\d]+[、.)]\s*)?改进提案")
# 下一章节（遇到它即停止抽取）
_NEXT_SECTION_RE = re.compile(r"^\s*#{1,4}\s+\S")
# 列表项：1. xxx / - xxx / ① xxx / (1) xxx
_ITEM_RE = re.compile(r"^\s*(?:(?:\d+[.)]|[①-⑨])|[-*])\s+(.+?)\s*$")


def extract_proposals(note: str) -> list:
    """从反思笔记抽取改进提案，最多 3 条。找不到章节返回空列表。"""
    if not note:
        return []
    lines = note.splitlines()
    start = None
    for i, line in enumerate(lines):
        if _SECTION_RE.match(line):
            start = i + 1
            break
    if start is None:
        return []
    items = []
    for line in lines[start:]:
        if _NEXT_SECTION_RE.match(line) and items:
            break
        m = _ITEM_RE.match(line)
        if m:
            items.append({"id": f"p{len(items) + 1}", "text": m.group(1),
                          "status": "pending", "decided_at": None, "decision_note": None})
            if len(items) == 3:
                break
    return items


def _load(conn, period):
    row = conn.execute("SELECT proposals_json FROM reflections WHERE period=?",
                       (period,)).fetchone()
    if row is None:
        raise ValueError(f"reflection not found: {period}")
    try:
        data = json.loads(row["proposals_json"]) if row["proposals_json"] else []
    except (ValueError, TypeError):
        data = []
    return data


def _save(conn, period, data):
    conn.execute("UPDATE reflections SET proposals_json=? WHERE period=?",
                 (json.dumps(data, ensure_ascii=False), period))
    conn.commit()


def merge_proposals(old: list, new: list) -> list:
    """重跑合并：新提案的 text 更新，但已决定提案的 status/时间戳/note 保留。"""
    decided = {p["id"]: p for p in old if p.get("status") in VALID_DECISIONS}
    merged = []
    for p in new:
        if p["id"] in decided:
            d = decided[p["id"]]
            merged.append({**p, "status": d["status"], "decided_at": d.get("decided_at"),
                           "decision_note": d.get("decision_note")})
        else:
            merged.append(p)
    return merged


def write_proposals(conn, period, note):
    """反思落库时调用：抽取 + 合并旧台账 + 写入。返回提案列表。"""
    new = extract_proposals(note)
    old = _load(conn, period)
    merged = merge_proposals(old, new)
    _save(conn, period, merged)
    return merged


def append_proposal(conn, period, text, source="coach"):
    """增量提交一条提案（教练/外部来源）：确保 reflection 行存在，按 text 去重追加 pending。
    已决定提案的 status/时间戳/note 不受影响。返回该提案 dict。"""
    row = conn.execute("SELECT 1 FROM reflections WHERE period=?", (period,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO reflections(period,findings_json,status,proposals_json) "
                     "VALUES(?,?,?,?)", (period, "[]", "pending", "[]"))
        conn.commit()
    old = _load(conn, period)
    tag = f"[{source}] {text}" if source else text
    for p in old:
        if p.get("text") == tag:
            return p
    nums = [int(p["id"][1:]) for p in old
            if str(p.get("id", "")).startswith("p") and p["id"][1:].isdigit()]
    item = {"id": f"p{max(nums or [0]) + 1}", "text": tag, "status": "pending",
            "decided_at": None, "decision_note": None}
    old.append(item)
    _save(conn, period, old)
    return item


def _derive_reflection_status(data: list) -> str:
    """12-17 D：由提案决策情况派生 reflections.status。

    全部 pending → new；部分已决 → partially_reviewed；全部已决（含
    implemented/verified）→ reviewed。无提案时保持 new（不参与派生）。
    """
    if not data:
        return "new"
    decided = [p for p in data if p.get("status", "pending") != "pending"]
    if not decided:
        return "new"
    return "reviewed" if len(decided) == len(data) else "partially_reviewed"


def _sync_reflection_status(conn, period, data):
    """把派生状态写回 reflections.status（console 读这一列）。"""
    conn.execute("UPDATE reflections SET status=? WHERE period=?",
                 (_derive_reflection_status(data), period))
    conn.commit()


def _write_status(conn, period, proposal_id, status, note=""):
    # 12-17 C 门禁：否决必须给理由，否则下轮反思无从判断「该不该再提」。
    # 在任何写入之前拦截——失败不得留下半改状态。
    if status == "rejected":
        clean = (note or "").strip()
        if len(clean) < MIN_REJECT_NOTE_CHARS:
            raise ValueError(
                "否决提案必须写决策理由（≥%d 字，说明为什么不采纳），"
                "否则下轮反思无法判断该不该再提同类提案"
                % MIN_REJECT_NOTE_CHARS)
    data = _load(conn, period)
    hit = None
    for p in data:
        if p["id"] == proposal_id:
            hit = p
            break
    if hit is None:
        raise ValueError(f"proposal not found: {proposal_id} in {period}")
    hit["status"] = status
    hit["decided_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    hit["decision_note"] = note or None
    _save(conn, period, data)
    # 12-17 D：决策后同步派生状态
    _sync_reflection_status(conn, period, data)
    return {"status": status, "proposal_id": proposal_id, "period": period,
            "decided_at": hit["decided_at"],
            "reflection_status": _derive_reflection_status(data)}


def decide_proposal(conn, period, proposal_id, decision, note=""):
    """批准/否决单条提案，写时间戳台账。重复决策以最后一次为准。"""
    if decision not in VALID_DECISIONS:
        raise ValueError(f"invalid decision: {decision}")
    return _write_status(conn, period, proposal_id, decision, note)


def mark_progress(conn, period, proposal_id, status, note=""):
    """推进已批准提案：approved → implemented（已落地）→ verified（已验证生效）。

    状态守卫：未批准不能直接实施，未实施不能直接验证（跳步 raise ValueError）。
    """
    if status not in VALID_PROGRESS:
        raise ValueError(f"invalid progress status: {status}")
    data = _load(conn, period)
    hit = next((p for p in data if p["id"] == proposal_id), None)
    if hit is None:
        raise ValueError(f"proposal not found: {proposal_id} in {period}")
    cur = hit.get("status", "pending")
    ok_from = ("approved", "implemented") if status == "implemented" else ("implemented", "verified")
    if cur not in ok_from:
        raise ValueError(
            f"invalid transition: {cur} -> {status} ({proposal_id} in {period})")
    return _write_status(conn, period, proposal_id, status, note)


def list_proposals(conn, period=None, status=None):
    """查询提案。period 可选；status 过滤（pending/approved/rejected）。"""
    sql = "SELECT period,proposals_json,created_at FROM reflections"
    params = []
    if period:
        sql += " WHERE period=?"
        params.append(period)
    sql += " ORDER BY created_at DESC"
    rows = conn.execute(sql, params).fetchall()
    out, by_status = [], {"pending": 0, "approved": 0, "rejected": 0,
                          "implemented": 0, "verified": 0}
    for r in rows:
        try:
            data = json.loads(r["proposals_json"]) if r["proposals_json"] else []
        except (ValueError, TypeError):
            data = []
        for p in data:
            st = p.get("status", "pending")
            by_status[st] = by_status.get(st, 0) + 1
            if status and st != status:
                continue
            out.append({**p, "period": r["period"]})
    return {"proposals": out, "by_status": by_status}
