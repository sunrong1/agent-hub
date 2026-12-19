"""2026-12-10 P1：nightly.generate_plan 的 ok_saved 分支补测。

三个历史事故场景（落库即取消/内容比对/超时）已在 test_nightly_timing.py 覆盖。
本文件补另两条以落库为准的分支：
  1) CLI 自己正常跑完说 ok、内容与既有版本相同 → ok_saved
  2) 12-09 事故：kill wrapper 留下孤儿 python 晚 2 分钟落库；轮询可能没捕获
     落地瞬间，但 CLI 结束后计划行已在 → 以落库为准，不误报 timeout
"""
import asyncio
import json
from datetime import datetime, timedelta, timezone

from hub import nightly
from hub.adapters import AgentResult


FIXED = [{"name": "锻炼", "start": "07:00", "end": "07:40"}]
DRAFT = {"fixed_blocks": FIXED, "tasks": [], "carry_over": []}


def _tomorrow():
    """与 nightly.generate_plan 相同的时区/算法动态算明天。

    12-12 修复：曾硬编码 "2026-12-11"，日期漂移一天后 generate_plan
    找的是新明天的计划行，两个 ok_saved 分支测试全部误报 timeout。
    """
    tz = timezone(timedelta(hours=8))
    return (datetime.now(tz) + timedelta(days=1)).strftime("%Y-%m-%d")


def _seed_kv(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks',?)",
                 (json.dumps(FIXED, ensure_ascii=False),))
    conn.commit()


class _Adapter:
    def __init__(self, status, delay=0.0, write_draft=None):
        self.status, self.delay, self.write_draft = status, delay, write_draft

    async def run(self, task, **kw):
        await asyncio.sleep(self.delay)
        if self.write_draft is not None:
            conn = self.write_draft[0]
            conn.execute(
                "INSERT INTO plans(plan_date,draft_json,generated_by,agent_id,status) "
                "VALUES(?,?,?,?,?)",
                (self.write_draft[1], json.dumps(DRAFT, ensure_ascii=False),
                 "hermes", "dev", "draft"))
            conn.commit()
        return AgentResult(status=self.status, answer="")


async def test_cli_ok_with_identical_draft_is_ok_saved(conn):
    """CLI 正常结束且内容与既有版本相同 → 以落库为准，不误报。"""
    tomorrow = _tomorrow()
    _seed_kv(conn)
    conn.execute("INSERT INTO plans(plan_date,draft_json,generated_by,agent_id,status) "
                 "VALUES(?,?,?,?,?)",
                 (tomorrow, json.dumps(DRAFT, ensure_ascii=False), "hermes", "dev", "draft"))
    conn.commit()
    r = await nightly.generate_plan(conn, {}, adapter=_Adapter("ok"))
    assert r["status"] == "ok_saved"
    assert "正常结束" in r["note"]


async def test_orphan_lands_after_cli_timeout_is_ok_saved(conn):
    """12-09 事故：孤儿进程晚落库，轮询没捕获瞬间，但以落库为准不误报 timeout。

    明天日期动态计算（_tomorrow），不再硬编码。
    before_key 防呆：调用前无计划行 → 落库的是本次新计划 → 可认。
    轮询间隔设大（5s），让 Adapter 在 sleep 期间完成并写库，
    模拟「CLI 结束/超时 → 计划行才出现」的时序。
    """
    tomorrow = _tomorrow()
    _seed_kv(conn)
    conn.execute("DELETE FROM plans WHERE plan_date=?", (tomorrow,))
    conn.commit()
    r = await nightly.generate_plan(
        conn, {"nightly_poll_s": 5},
        adapter=_Adapter("timeout", delay=0.3, write_draft=(conn, tomorrow)))
    assert r["status"] == "ok_saved"
    # 以落库为准；具体 note 取决于轮询是否捕获落地瞬间，两个分支都算对
    assert "以落库为准" in r["note"]
