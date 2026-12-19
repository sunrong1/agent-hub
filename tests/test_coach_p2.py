"""P2 教练闭环：提案增量提交 + 周报训练段。TDD。"""
import json
import sqlite3

import pytest

from hub import admission, proposals, report


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE reflections (id INTEGER PRIMARY KEY, period TEXT UNIQUE, "
              "findings_json TEXT, proposals_json TEXT, status TEXT, created_at TEXT)")
    yield c
    c.close()


def test_append_creates_row_and_pending(conn):
    item = proposals.append_proposal(conn, "daily:2026-12-18", "补8个数字证据", source="coach")
    assert item["status"] == "pending"
    assert item["text"] == "[coach] 补8个数字证据"
    row = conn.execute("SELECT proposals_json FROM reflections WHERE period='daily:2026-12-18'").fetchone()
    assert row is not None
    assert json.loads(row["proposals_json"])[0]["id"] == item["id"]


def test_append_dedup_same_text(conn):
    a = proposals.append_proposal(conn, "daily:2026-12-18", "补8个数字证据")
    b = proposals.append_proposal(conn, "daily:2026-12-18", "补8个数字证据")
    assert a["id"] == b["id"]
    data = json.loads(conn.execute("SELECT proposals_json FROM reflections WHERE period='daily:2026-12-18'").fetchone()["proposals_json"])
    assert len(data) == 1


def test_append_preserves_decided(conn):
    proposals.append_proposal(conn, "daily:2026-12-18", "旧提案")
    proposals.decide_proposal(conn, "daily:2026-12-18", "p1", "approved", note="ok")
    proposals.append_proposal(conn, "daily:2026-12-18", "新提案")
    data = json.loads(conn.execute("SELECT proposals_json FROM reflections WHERE period='daily:2026-12-18'").fetchone()["proposals_json"])
    p1 = next(p for p in data if p["id"] == "p1")
    assert p1["status"] == "approved"
    assert len(data) == 2


def test_append_id_increment(conn):
    proposals.append_proposal(conn, "daily:2026-12-18", "甲")
    item = proposals.append_proposal(conn, "daily:2026-12-18", "乙")
    assert item["id"] == "p2"


def test_capability_registered():
    spec = admission.CAPABILITIES.get("proposal_submit")
    assert spec is not None, "proposal_submit 必须注册，否则 fail-closed 拒绝"
    assert spec.target == "proposals"
    assert spec.access == "write"


@pytest.mark.asyncio
async def test_training_section_ok():
    state = {"sessions_total": 1, "weekly_target": {"fragment": 3, "full_mock": 1},
             "last_session": {"date": "2026-12-18", "mode": "测开管理R1", "scores": {"Q1": 2}},
             "weak_queue": ["补8个数字", "自我介绍零数字"]}

    async def fake(cmd):
        return report._Proc(0, stdout=json.dumps(state, ensure_ascii=False))

    text = await report.training_section(fake)
    assert "累计1场" in text
    assert "测开管理R1" in text
    assert "补8个数字" in text


@pytest.mark.asyncio
async def test_training_section_offline():
    async def fake(cmd):
        return report._Proc(1, stderr="timeout")

    text = await report.training_section(fake)
    assert "不可读" in text


@pytest.mark.asyncio
async def test_training_section_badjson():
    async def fake(cmd):
        return report._Proc(0, stdout="not-json")

    text = await report.training_section(fake)
    assert "解析失败" in text
