"""用新键重建 harvest 数据：删旧键行 → 从上游全量重采（dev 本机 + claw SSH）。

背景：旧键 session:model:last_seen 混着合法 task 桶 + 同桶历史快照残留，无法
按旧键精确折叠（缺 task/base_url）。上游 session_model_usage 是权威数据源，
新代码已按 task 维度建键，故全量重建最干净。

用法：--dry-run 只报告；默认执行。执行前请确保已备份 hub.db。
"""
import sqlite3
import sys
import os
from dotenv import load_dotenv

sys.path.insert(0, "/opt/hub/src")
from hub import db as hubdb, harvest, trace

load_dotenv("/opt/hub/.env")
DB = "/opt/hub/hub.db"
dry = "--dry-run" in sys.argv

conn = hubdb.connect(DB)

# 旧格式行：source_ref 形如 session:model:last_seen（含时间戳，末尾是大数）
# 新格式：session:model:provider:base_url:task（末尾是 task，多为 '' 或英文名）
old_rows = conn.execute("SELECT id,source_ref FROM model_calls").fetchall()
def is_old(ref):
    parts = (ref or "").split(":")
    # 旧键恰好3段且最后一段是纯数字时间戳；新键≥5段或末段非纯数字
    return len(parts) == 3 and parts[-1].replace(".", "", 1).isdigit()

old = [r for r in old_rows if is_old(r["source_ref"])]
new = [r for r in old_rows if not is_old(r["source_ref"])]
print("现有 model_calls: %d (旧格式 %d / 新格式 %d)" % (len(old_rows), len(old), len(new)))

if dry:
    print("[DRY-RUN] 将删除 %d 旧行，然后从上游重建 dev+claw" % len(old))
    sys.exit(0)

# 1) 删旧行 + 对应孤儿 span（旧 trace_id 由旧 source_ref 派生）
old_refs = {r["source_ref"] for r in old}
for ref in old_refs:
    import hashlib
    d = hashlib.md5(ref.encode()).digest()
    tid = format(int.from_bytes(d[:16], "big") or 1, "032x")
    conn.execute("DELETE FROM spans WHERE trace_id=? AND name='hub.harvest'", (tid,))
conn.execute("DELETE FROM model_calls WHERE source_ref IN (%s)" %
             ",".join("?" * len(old_refs)), list(old_refs))
conn.commit()
print("已删 %d 旧行 + 对应 span" % len(old))

# 2) 从上游全量重采
opts = dict(os.environ)
statedb = opts.get("HERMES_STATEDB", "/root/.hermes/state.db")
n_dev = harvest.harvest_hermes(conn, statedb)
print("dev 重采新增:", n_dev)
n_claw = harvest.harvest_claw(conn, opts)
print("claw 重采新增:", n_claw)

total = conn.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0]
spans = conn.execute("SELECT COUNT(*) FROM spans WHERE name='hub.harvest'").fetchone()[0]
print("重建后 model_calls: %d | hub.harvest spans: %d" % (total, spans))
# 幂等复跑验证
n2 = harvest.harvest_hermes(conn, statedb)
print("幂等复跑 dev 应新增0:", n2)
