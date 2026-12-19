import json
from datetime import datetime, timedelta, timezone
from hub import nightly
from hub.adapters import AgentResult

async def test_saved_despite_process_timeout(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks','[]')")
    conn.commit()
    tomorrow = (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=1)).strftime("%Y-%m-%d")
    class FakeAdapter:
        async def run(self, task, **kw):
            conn.execute("INSERT INTO plans(plan_date,draft_json,generated_by) VALUES(?,?,?)",
                         (tomorrow, json.dumps({"fixed_blocks": [], "tasks": []}), "hermes"))
            conn.commit()
            return AgentResult(status="timeout")
    r = await nightly.generate_plan(conn, {}, adapter=FakeAdapter())
    assert r["status"] == "ok_saved"

async def test_no_save_reports_timeout(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks','[]')")
    conn.commit()
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="timeout")
    r = await nightly.generate_plan(conn, {}, adapter=FakeAdapter())
    assert r["status"] == "timeout"
