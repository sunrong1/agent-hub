"""12-18：公司侧要点注入的输入丢失防护。

实测：worklog id=4(2026-12-15) / id=5(2026-12-16) 的 blocks_json 与 summary **都是 NULL**，
只有 raw_text。而 `worklog.save_worklog` 保证 summary 非空（`make_summary(blocks) or
raw_text.strip()[:300]`），`worklog_write` 是唯一调用方 —— 说明这两条**绕过了 MCP 写入路径**
（来源未确认，不是 save_worklog 写的）。

后果：`nightly.generate_plan` 用 `wl["summary"]` 注入公司侧要点 → 拿到 None →
prompt 里出现字面量 "None" → 计划里公司要点变成「无（最近一条工作日志摘要为 None）」。
用户明明上报了工作记录，计划里却是空的 —— 典型的「输入丢失」类故障。

修法：消费侧兜底 —— summary 为空时回落 raw_text，绝不把 None 塞进 prompt。
"""
import asyncio
import json
from datetime import datetime, timedelta, timezone

from hub import nightly

FIXED = [{"name": "锻炼", "start": "07:00", "end": "07:40"}]


def _today():
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


def _tomorrow():
    return (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=1)).strftime("%Y-%m-%d")


def _seed_kv(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks',?)",
                 (json.dumps(FIXED, ensure_ascii=False),))
    conn.commit()


class _Capture:
    def __init__(self, conn):
        self.conn = conn
        self.task = None

    async def run(self, task, **kw):
        self.task = task
        self.conn.execute(
            "INSERT OR REPLACE INTO plans(plan_date,draft_json,generated_by,agent_id,status)"
            " VALUES(?,?,?,?,?)",
            (_tomorrow(), json.dumps({"fixed_blocks": FIXED, "tasks": [], "carry_over": []},
                                     ensure_ascii=False), "hermes", "dev", "draft"))
        self.conn.commit()
        return None


def test_company_digest_falls_back_to_raw_text(conn):
    """summary 为 NULL 时必须回落 raw_text —— 不得把 None 写进 prompt。"""
    _seed_kv(conn)
    raw = "2026-12-16（周三）：AI for 测试规划主笔 4h+；面试 2 名研究生候选人。"
    conn.execute("INSERT INTO worklog(log_date,raw_text,blocks_json,summary) "
                 "VALUES(?,?,NULL,NULL)", (_today(), raw))
    conn.commit()

    ad = _Capture(conn)
    asyncio.run(nightly.generate_plan(conn, {}, adapter=ad))
    assert raw in ad.task, "summary 为 NULL 时没有回落 raw_text → 公司要点丢失"
    assert "None" not in ad.task, "prompt 里出现了字面量 None"


def test_company_digest_prefers_summary_when_present(conn):
    """summary 有值时仍优先用它（结构化要点比原文更适合喂 prompt）。"""
    _seed_kv(conn)
    conn.execute("INSERT INTO worklog(log_date,raw_text,blocks_json,summary) "
                 "VALUES(?,?,NULL,?)",
                 (_today(), "原始长文本" * 50, "09:00-10:30 结构化要点"))
    conn.commit()

    ad = _Capture(conn)
    asyncio.run(nightly.generate_plan(conn, {}, adapter=ad))
    assert "09:00-10:30 结构化要点" in ad.task


def test_company_digest_empty_string_summary_falls_back(conn):
    """summary 是空串（make_summary 对无 blocks 返回 ""）同样要回落。"""
    _seed_kv(conn)
    raw = "自由文本记录，无时间块"
    conn.execute("INSERT INTO worklog(log_date,raw_text,blocks_json,summary) "
                 "VALUES(?,?,NULL,'')", (_today(), raw))
    conn.commit()

    ad = _Capture(conn)
    asyncio.run(nightly.generate_plan(conn, {}, adapter=ad))
    assert raw in ad.task


def test_company_digest_absent_worklog_still_explicit(conn):
    """完全没有 worklog 时给明确提示（原有行为不回归）。"""
    _seed_kv(conn)
    ad = _Capture(conn)
    asyncio.run(nightly.generate_plan(conn, {}, adapter=ad))
    assert "无公司工作日志" in ad.task
    assert "None" not in ad.task


def test_company_digest_fallback_is_truncated(conn):
    """兜底取 raw_text 也要有上限，避免超长原文撑爆 prompt。"""
    _seed_kv(conn)
    raw = "长" * 5000
    conn.execute("INSERT INTO worklog(log_date,raw_text,blocks_json,summary) "
                 "VALUES(?,?,NULL,NULL)", (_today(), raw))
    conn.commit()

    ad = _Capture(conn)
    asyncio.run(nightly.generate_plan(conn, {}, adapter=ad))
    assert "长" * 5000 not in ad.task, "raw_text 兜底未截断"
    assert "长" * 300 in ad.task, "兜底截断过短，丢了实质内容"
