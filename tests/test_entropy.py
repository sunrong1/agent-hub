"""E1 熵审计：entropy_stats 四指标 + 周反思熵审计小节（确定性统计，非模型生成）。"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from hub import entropy, proposals, reflector
from hub.adapters import AgentResult


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_entropy_stats_empty(conn):
    s = entropy.entropy_stats(conn, days=7)
    assert s["proposals"] == {"pending": 0, "approved": 0, "rejected": 0, "implemented": 0, "verified": 0}
    assert s["entropy_new"] == 0 and s["entropy_resolved"] == 0 and s["e_net"] == 0
    assert s["scheduler"]["total"] == 0 and s["scheduler"]["failure_rate"] == 0.0
    assert s["plans_stale"] == 0


def test_entropy_stats_with_data(conn):
    now = datetime.now(timezone.utc)
    db = conn
    # 反思 + 2 条提案（本期新增），其中 p1 已批准（本期解决）
    db.execute(
        "INSERT INTO reflections(period,findings_json,status,proposals_json,created_at) "
        "VALUES('daily:2026-12-09','{}','new','[]',?)",
        (_iso(now - timedelta(days=1)),))
    proposals.write_proposals(db, "daily:2026-12-09", "## 改进提案\n1. 甲\n2. 乙")
    proposals.decide_proposal(db, "daily:2026-12-09", "p1", "approved")
    # scheduler：4 ok + 1 error → 失败率 0.2
    for _ in range(4):
        db.execute("INSERT INTO scheduler_job_runs(job_id,started_at,finished_at,status) "
                   "VALUES('j',?,?,'ok')", (_iso(now), _iso(now)))
    db.execute("INSERT INTO scheduler_job_runs(job_id,started_at,finished_at,status,error) "
               "VALUES('j',?,?,'error','boom')", (_iso(now), _iso(now)))
    # 积压：10 天前的 draft（窗口 7 天 → stale）
    db.execute("INSERT INTO plans(plan_date,draft_json,status,created_at) "
               "VALUES('2026-12-01','{}','draft',?)", (_iso(now - timedelta(days=10)),))
    # 新鲜 draft（窗口内 → 不算积压）
    db.execute("INSERT INTO plans(plan_date,draft_json,status,created_at) "
               "VALUES('2026-12-10','{}','draft',?)", (_iso(now),))
    db.commit()
    s = entropy.entropy_stats(conn, days=7)
    assert s["proposals"] == {"pending": 1, "approved": 1, "rejected": 0, "implemented": 0, "verified": 0}
    assert s["entropy_new"] == 2 and s["entropy_resolved"] == 1 and s["e_net"] == 1
    assert s["scheduler"]["total"] == 5 and s["scheduler"]["failures"] == 1
    assert abs(s["scheduler"]["failure_rate"] - 0.2) < 1e-9
    assert s["plans_stale"] == 1


async def test_weekly_reflection_appends_entropy_section(conn):
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer="# 周反思\n## 改进提案\n1. 补测试")
    async def fake_exec(cmd):
        return 0, "", ""
    r = await reflector.run_reflection(
        conn, {}, adapter=FakeAdapter(), executor=fake_exec,
        period="weekly:2026-W50", label="周反思", entropy=True)
    row = conn.execute("SELECT findings_json FROM reflections WHERE period=?",
                       ("weekly:2026-W50",)).fetchone()
    note = json.loads(row[0])["note"]
    assert "熵审计" in note
    assert "E_net" in note
    # 熵统计也进 findings_json，便于后续只读消费
    assert "entropy" in json.loads(row[0])


async def test_daily_reflection_no_entropy_section(conn):
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer="# 反思\n无提案")
    async def fake_exec(cmd):
        return 0, "", ""
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(), executor=fake_exec,
                                   period="daily:2026-12-11")
    row = conn.execute("SELECT findings_json FROM reflections WHERE period=?",
                       ("daily:2026-12-11",)).fetchone()
    assert "熵审计" not in json.loads(row[0])["note"]
