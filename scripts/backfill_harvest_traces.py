"""一次性回填：为历史 model_calls 补 hub.harvest span（幂等，可重复运行）。

dry-run 模式只统计，不写入。用法：
    PYTHONPATH=src venv/bin/python scripts/backfill_harvest_traces.py --dry-run
    PYTHONPATH=src venv/bin/python scripts/backfill_harvest_traces.py
"""
import argparse
import os
import sqlite3
import sys

DB = os.environ.get("HUB_DB", "/opt/hub/hub.db")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
    from hub import trace

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT m.source_ref, m.agent, m.model, m.prompt_tokens,
               m.completion_tokens, m.source, m.called_at
        FROM model_calls m
        WHERE NOT EXISTS (
            SELECT 1 FROM spans s WHERE s.name='hub.harvest'
              AND json_extract(s.attrs_json,'$.\"hub.source_ref\"') = m.source_ref)
    """).fetchall()
    print("待回填 model_calls: %d 条" % len(rows))
    if args.dry_run:
        for r in rows[:3]:
            print("  样例:", r["source_ref"], r["agent"], r["called_at"])
        print("dry-run: 不写入")
        return

    n = 0
    for r in rows:
        before = conn.total_changes
        trace.record_harvest_span(
            conn, source_ref=r["source_ref"], agent=r["agent"],
            model=r["model"], input_tokens=r["prompt_tokens"],
            output_tokens=r["completion_tokens"], source=r["source"],
            called_at=r["called_at"])
        n += conn.total_changes - before
        if n and n % 100 == 0:
            conn.commit()
    conn.commit()
    print("已补写 span: %d 条" % n)
    print("当前 spans 总数:", conn.execute("SELECT COUNT(*) FROM spans").fetchone()[0])


if __name__ == "__main__":
    main()
