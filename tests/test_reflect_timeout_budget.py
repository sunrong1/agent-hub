"""两层超时预算不得冲突（12-18）。

12-17 实测根因：`nightly_reflect` 的 JobSpec **没写 timeout** → 外层落到
`DEFAULT_JOB_TIMEOUT=300`，而 reflector 内层申请 `reflect_timeout_s=600`
→ 外层先杀内层，内层 600s 从未生效（duration_ms=300013 精确卡在 300s 线）。

12-18 定档（用户指令：最长超时 600s）：
  · 外层 JobSpec.timeout = REFLECT_TIMEOUT = 600（硬预算，含落库 + 推飞书）
  · 内层 reflector timeout_s 上限 = 540（留 60s 给落库、写提案、推飞书）
外层必须**严格大于**内层，否则外层先杀 → 反思必然降级成模板版。
"""
import pytest

from hub import jobs, reflector
from hub.adapters import AgentResult

# reflector 内层上限（与 reflector.py 保持一致；这里写死是为了独立校验）
INNER_CAP = 540


def _spec(job_id):
    for s in jobs.JOBS:
        if s.id == job_id:
            return s
    raise AssertionError("作业 %s 未注册" % job_id)


@pytest.mark.parametrize("job_id", ["nightly_reflect", "weekly_reflect"])
def test_reflect_jobs_declare_outer_timeout(job_id):
    """反思类作业必须显式声明外层超时，不能落到全局默认（12-17 就是这么挂的）。"""
    spec = _spec(job_id)
    assert spec.timeout is not None, (
        "%s 没写 JobSpec.timeout → 外层落到 DEFAULT_JOB_TIMEOUT，"
        "内层 reflect_timeout_s 永远不生效" % job_id)
    assert spec.timeout == jobs.REFLECT_TIMEOUT == 600, (
        "%s 外层超时=%r，应为 REFLECT_TIMEOUT=600" % (job_id, spec.timeout))


@pytest.mark.parametrize("job_id", ["nightly_reflect", "weekly_reflect"])
def test_outer_budget_strictly_exceeds_inner(job_id):
    """外层必须严格大于内层上限，否则外层先杀内层（12-17 故障形态）。"""
    spec = _spec(job_id)
    assert spec.timeout > INNER_CAP, (
        "%s 外层 %ss <= 内层上限 %ss → 外层先杀，反思必然降级"
        % (job_id, spec.timeout, INNER_CAP))


async def test_inner_default_is_540(conn):
    seen = {}

    class FakeAdapter:
        async def run(self, task, **kw):
            seen.update(kw)
            return AgentResult(status="ok", answer="x")

    async def fake_exec(cmd):
        return 0, "", ""

    async def fake_push(t):
        pass

    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert seen.get("timeout_s") == INNER_CAP, (
        "内层默认应留 60s 余量给落库+推送，实际=%r" % seen.get("timeout_s"))


async def test_inner_opt_capped_at_540(conn):
    """opts 可调低，但上限锁死 540s（不超过外层 600s 预算）。"""
    seen = {}

    class FakeAdapter:
        async def run(self, task, **kw):
            seen.update(kw)
            return AgentResult(status="ok", answer="x")

    async def fake_exec(cmd):
        return 0, "", ""

    async def fake_push(t):
        pass

    await reflector.run_reflection(conn, {"reflect_timeout_s": 9999},
                                   adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert seen.get("timeout_s") == INNER_CAP

    seen.clear()
    await reflector.run_reflection(conn, {"reflect_timeout_s": 120},
                                   adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert seen.get("timeout_s") == 120, "opts 调低必须生效"
