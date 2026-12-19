"""公司工作日志（2026-12-11）：用户经 WorkBuddy 通道上报的时间块记录。

职责单一：存储 + 容错解析 + 确定性摘要。对账推理在 reflector，调度在 service——
本模块不做任何 LLM 调用。
"""
import json
import re


def parse_blocks(raw_text):
    """从 markdown 表格解析时间块。容错：4 列（时间|计划|实际|偏差）或
    5 列（时间|类别|计划|实际|偏差，12-12 用户加了类别列）；分隔行（---）与空列跳过；
    解析不出 ≥1 个有效块返回 None（保留 raw 即可）。"""
    blocks = []
    for line in raw_text.splitlines():
        if "|" not in line or set(line.strip()) <= {"|", "-", " ", ":"}:
            continue
        cols = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cols) < 2 or not cols[0]:
            continue
        if not re.match(r"^\d{1,2}:\d{2}", cols[0]):
            continue
        if len(cols) >= 5:
            # 5 列：时间|类别|计划|实际|偏差（类别列丢弃）
            blocks.append({"time": cols[0], "plan": cols[2],
                           "actual": cols[3], "deviation": cols[4]})
        else:
            blocks.append({
                "time": cols[0],
                "plan": cols[1] if len(cols) > 1 else "",
                "actual": cols[2] if len(cols) > 2 else "",
                "deviation": cols[3] if len(cols) > 3 else "",
            })
    return blocks or None


def make_summary(blocks):
    """确定性要点摘要：每块一行「时间 计划要点」。供 prompt 嵌入，模型不得改写。"""
    if not blocks:
        return ""
    lines = []
    for b in blocks:
        row = f"{b['time']} {b['plan'][:40]}".rstrip()
        if b.get("actual"):
            row += f"（实际{b['actual']}）"
        if b.get("deviation"):
            row += f" 偏差:{b['deviation'][:30]}"
        lines.append(row)
    return "\n".join(lines)


def save_worklog(conn, log_date, raw_text, blocks=None):
    """UPSERT：同日重报覆盖（记录会随当天推进多次上报）。解析失败不阻断——raw 始终落库。"""
    if not raw_text or not raw_text.strip():
        raise ValueError("worklog 内容为空")
    if blocks is None:
        blocks = parse_blocks(raw_text)
    summary = make_summary(blocks) or raw_text.strip()[:300]
    conn.execute(
        "INSERT INTO worklog(log_date, raw_text, blocks_json, summary) VALUES(?,?,?,?) "
        "ON CONFLICT(log_date) DO UPDATE SET raw_text=excluded.raw_text, "
        "blocks_json=excluded.blocks_json, summary=excluded.summary",
        (log_date, raw_text,
         json.dumps(blocks, ensure_ascii=False) if blocks else None, summary))
    conn.commit()
    return {"ok": True, "log_date": log_date,
            "blocks": len(blocks) if blocks else 0, "summary_len": len(summary)}


def get_worklog(conn, log_date):
    row = conn.execute("SELECT * FROM worklog WHERE log_date=?", (log_date,)).fetchone()
    return dict(row) if row else None


def get_latest(conn, days_back=7):
    """最近一条（默认 7 天窗口内）。nightly_plan 嵌入公司侧要点用。"""
    row = conn.execute(
        "SELECT * FROM worklog WHERE log_date >= date('now', ?) "
        "ORDER BY log_date DESC LIMIT 1", (f"-{int(days_back)} days",)).fetchone()
    return dict(row) if row else None
