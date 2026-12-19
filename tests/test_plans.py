import json
import pytest
from hub import plans

FIXED = [{"name": "锻炼", "start": "07:00", "end": "07:40"}]

def _seed(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks',?)",
                 (json.dumps(FIXED, ensure_ascii=False),))
    conn.commit()

def _draft(**kw):
    d = {"fixed_blocks": FIXED, "tasks": [{"title": "复习", "start": "09:00"}]}
    d.update(kw)
    return d

def test_save_requires_fixed_blocks_verbatim(conn):
    _seed(conn)
    with pytest.raises(ValueError):
        plans.save_plan(conn, "2026-12-07", _draft(fixed_blocks=[]))

def test_save_idempotent(conn):
    _seed(conn)
    plans.save_plan(conn, "2026-12-07", _draft())
    plans.save_plan(conn, "2026-12-07", _draft())
    assert conn.execute("SELECT COUNT(*) FROM plans").fetchone()[0] == 1

def test_late_task_rejected(conn):
    _seed(conn)
    with pytest.raises(ValueError):
        plans.save_plan(conn, "2026-12-07", _draft(tasks=[{"title": "x", "start": "23:00"}]))

def test_approve_state_machine(conn):
    _seed(conn)
    plans.save_plan(conn, "2026-12-07", _draft(), generated_by="hermes")
    r = plans.approve_plan(conn, "2026-12-07")
    assert r["status"] == "approved" and r["summary"]
    r2 = plans.approve_plan(conn, "2026-12-07")
    assert r2["status"] == "already_approved"
