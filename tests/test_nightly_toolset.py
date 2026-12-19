"""12-18：nightly_plan 收敛工具面 —— 只留 hub MCP，物理禁用环境探索。

实测根因（/root/.hermes/state.db，11 次 22:00 oneshot 会话）：
  落库前 assistant 轮数呈双峰 —— 好日子 1~3 轮（23~81s），坏日子 18~55 轮（最长 651s）。
  落库前工具调用累计：terminal 112 / execute_code 45 / search_files 15 /
  tool_describe 12 / read_file 12 —— **全是与「生成明日计划」无关的环境探索**
  （查 sqlite 表结构、翻 git 仓库、重读 prompt 里已给的 fixed_blocks/north_star/worklog），
  plan_save 之后还要做 4 轮回读核验。

修法：`hermes -z ... -t hub` 只保留 hub 的 MCP 工具 + tool_search/tool_describe/tool_call，
terminal / execute_code / file / web / browser / skills 全部物理消失（实测验证 MCP 调用链路正常）。
prompt 相应补「周几」（agent 不再能跑 `date`）与执行纪律段。
"""
import asyncio
import inspect
import json
from datetime import datetime, timedelta, timezone

import pytest

from hub import nightly
from hub.adapters import hermes as hermes_mod

FIXED = [{"name": "锻炼", "start": "07:00", "end": "07:40"}]


def _tomorrow():
    return (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=1))


def _seed_kv(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks',?)",
                 (json.dumps(FIXED, ensure_ascii=False),))
    conn.commit()


class _Capture:
    """捕获 generate_plan 传给 adapter 的 task 与 kwargs。"""

    def __init__(self, conn):
        self.conn = conn
        self.task = None
        self.kw = None

    async def run(self, task, **kw):
        self.task = task
        self.kw = kw
        # 立刻把计划写库，让 generate_plan 的「落库即取消」轮询收敛
        tomorrow = _tomorrow().strftime("%Y-%m-%d")
        self.conn.execute(
            "INSERT OR REPLACE INTO plans(plan_date,draft_json,generated_by,agent_id,status)"
            " VALUES(?,?,?,?,?)",
            (tomorrow, json.dumps({"fixed_blocks": FIXED, "tasks": [], "carry_over": []},
                                  ensure_ascii=False), "hermes", "dev", "draft"))
        self.conn.commit()
        return None


# ---------- 工具面收敛 ----------

def test_generate_plan_restricts_toolsets_to_hub(conn):
    """必须显式传 toolsets=['hub'] —— 否则 agent 又能跑 terminal 无限探索。"""
    _seed_kv(conn)
    ad = _Capture(conn)
    asyncio.run(nightly.generate_plan(conn, {}, adapter=ad))
    assert ad.kw is not None, "adapter.run 没被调用"
    assert ad.kw.get("toolsets") == ["hub"], (
        "toolsets=%r，应为 ['hub']（只留 hub MCP，禁掉 terminal/execute_code/file/web）"
        % (ad.kw.get("toolsets"),))


def test_hermes_adapter_emits_dash_t_flag():
    """adapter 必须把 toolsets 落到命令行 `-t hub`，否则隔离不生效。"""
    src = inspect.getsource(hermes_mod.HermesAdapter.run)
    assert '"-t"' in src or "'-t'" in src, "HermesAdapter.run 没有拼 -t 参数"
    assert "toolsets" in src, "HermesAdapter.run 没有 toolsets 形参"


def test_hermes_adapter_toolsets_default_none():
    """默认不传 -t（保持既有行为，reflector 等调用方不受影响）。"""
    sig = inspect.signature(hermes_mod.HermesAdapter.run)
    assert sig.parameters["toolsets"].default is None


# ---------- prompt 纪律 ----------

def test_plan_task_has_execution_discipline():
    """prompt 必须写明「信息已齐、禁止探索、只调一次 plan_save、禁止回读核验」。"""
    t = nightly.PLAN_TASK
    assert "禁止探索" in t, "缺禁止探索硬约束"
    assert "plan_save" in t
    assert "回读核验" in t, "缺「保存后禁止回读核验」"
    assert "terminal" in t and "execute_code" in t, "未点名被禁的工具"


def test_plan_task_has_weekday_placeholder():
    """agent 不再能跑 `date`，周几必须由 prompt 直接给。"""
    assert "{weekday}" in nightly.PLAN_TASK


def test_generate_plan_injects_correct_weekday(conn):
    _seed_kv(conn)
    ad = _Capture(conn)
    asyncio.run(nightly.generate_plan(conn, {}, adapter=ad))
    tomorrow = _tomorrow()
    cn = "一二三四五六日"[tomorrow.weekday()]
    assert "周%s" % cn in ad.task, (
        "task 里没有正确的周几（应为 周%s），agent 被禁用 terminal 后无法自行查日期" % cn)
    assert tomorrow.strftime("%Y-%m-%d") in ad.task
