import json
from hub import plans

def _seed_draft(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks','[]')")
    plans.save_plan(conn, "2026-12-11", {"fixed_blocks": [], "tasks": [{"title": "投递NVIDIA", "start": "08:00"}]}, generated_by="hermes")

async def test_push_draft_notifies_but_keeps_draft(conn):
    _seed_draft(conn)
    calls = []
    async def fake_exec(cmd):
        calls.append(cmd)
        class P:
            returncode = 0
            async def wait(self): return 0
        return P()
    r = await plans.push_draft_for_approval(conn, "2026-12-11", ssh_host="root@claw.test", executor=fake_exec)
    assert r["status"] == "draft"
    assert len(calls) == 1  # 只推通知，不写 today-plan 文件
    joined = " ".join(calls[0])
    # 12-11 起草案推送改飞书（dev 本机直发）
    assert "feishu" in joined and "待批准" in joined and "投递NVIDIA" in joined
    row = conn.execute("SELECT status FROM plans WHERE plan_date='2026-12-11'").fetchone()
    assert row[0] == "draft"

async def test_push_draft_missing_plan(conn):
    r = await plans.push_draft_for_approval(conn, "2027-01-01", executor=None)
    assert r["status"] == "missing"
