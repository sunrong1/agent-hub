"""12-18：nightly_plan 两层超时预算 —— 全局最长 600s（用户指令）。

背景：nightly_plan 原本要 1200s 外层 / 900s 内层，因为 agent 在落库前做 18~55 轮
环境探索（terminal 112 次 / execute_code 45 次）。12-18 工具面收敛到 `-t hub` 后，
实测 78.2s / 1 次 API / 0 次工具调用 —— 600s 已有 7.7 倍余量，可以收口。

约束（与 reflector 同一条纪律）：外层 JobSpec.timeout 必须**严格大于**内层 timeout_s，
否则外层先杀内层（12-17 nightly_reflect duration_ms=300013 的故障形态）。
"""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from hub import jobs, nightly

INNER_DEFAULT = 540
# generate_plan 的落库轮询窗口 = timeout_s + 30，必须仍在 外层预算 之内
POLL_MARGIN = 30
FIXED = [{"name": "锻炼", "start": "07:00", "end": "07:40"}]


def _tomorrow():
    return (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=1)).strftime("%Y-%m-%d")


def _seed_kv(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks',?)",
                 (json.dumps(FIXED, ensure_ascii=False),))
    conn.commit()


class _Capture:
    def __init__(self, conn):
        self.conn = conn
        self.kw = None

    async def run(self, task, **kw):
        self.kw = kw
        self.conn.execute(
            "INSERT OR REPLACE INTO plans(plan_date,draft_json,generated_by,agent_id,status)"
            " VALUES(?,?,?,?,?)",
            (_tomorrow(), json.dumps({"fixed_blocks": FIXED, "tasks": [], "carry_over": []},
                                     ensure_ascii=False), "hermes", "dev", "draft"))
        self.conn.commit()
        return None


def test_nightly_outer_budget_is_600():
    """全局最长超时 600s —— 1200s 是工具面收敛前的历史遗留。"""
    assert jobs.NIGHTLY_TIMEOUT == 600, (
        "NIGHTLY_TIMEOUT=%r，应为 600（用户指令：最长超时 600s）" % jobs.NIGHTLY_TIMEOUT)


def test_nightly_outer_strictly_exceeds_inner():
    assert jobs.NIGHTLY_TIMEOUT > INNER_DEFAULT, (
        "外层 %ss <= 内层默认 %ss → 外层先杀，计划必然 timeout"
        % (jobs.NIGHTLY_TIMEOUT, INNER_DEFAULT))


def test_nightly_poll_window_fits_in_outer_budget():
    """generate_plan 的轮询 deadline = timeout_s + 30，必须不超过外层预算。"""
    assert INNER_DEFAULT + POLL_MARGIN <= jobs.NIGHTLY_TIMEOUT, (
        "轮询窗口 %ds 超出外层预算 %ds → 轮询还没结束外层就杀了"
        % (INNER_DEFAULT + POLL_MARGIN, jobs.NIGHTLY_TIMEOUT))


def test_generate_plan_inner_default_is_540(conn):
    _seed_kv(conn)
    ad = _Capture(conn)
    asyncio.run(nightly.generate_plan(conn, {}, adapter=ad))
    assert ad.kw.get("timeout_s") == INNER_DEFAULT, (
        "内层默认 timeout_s=%r，应为 540" % ad.kw.get("timeout_s"))


def test_generate_plan_inner_opt_still_overridable(conn):
    """opts 仍可调低（测试与补跑场景需要）。"""
    _seed_kv(conn)
    ad = _Capture(conn)
    asyncio.run(nightly.generate_plan(conn, {"nightly_timeout_s": 5}, adapter=ad))
    assert ad.kw.get("timeout_s") == 5


@pytest.mark.parametrize("job_id", ["nightly_plan", "nightly_plan_catchup"])
def test_nightly_jobs_use_nightly_timeout(job_id):
    spec = next((s for s in jobs.JOBS if s.id == job_id), None)
    assert spec is not None, "注册表里没有 %s" % job_id
    assert spec.timeout == jobs.NIGHTLY_TIMEOUT == 600
