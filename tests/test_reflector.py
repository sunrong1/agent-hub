import json
from hub import reflector
from hub.adapters import AgentResult

async def test_reflection_saves_writes_pushes(conn):
    calls, pushed = [], []
    async def fake_exec(cmd):
        calls.append(cmd); return 0, "", ""
    async def fake_push(t):
        pushed.append(t)
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer="做对了：评测链路上线")
    r = await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                       executor=fake_exec, push=fake_push)
    assert r["degraded"] is False and r["vault"] is True
    row = conn.execute("SELECT period,findings_json FROM reflections").fetchone()
    assert row["period"].startswith("daily:")
    assert "评测链路上线" in row["findings_json"]
    assert pushed and len(calls) == 1

async def test_reflection_degraded_template(conn):
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="timeout")
    r = await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                       executor=fake_exec, push=fake_push)
    assert r["degraded"] is True
    row = conn.execute("SELECT findings_json FROM reflections").fetchone()
    assert "降级" in row["findings_json"]

async def test_reflection_timeout_default_600(conn):
    """默认超时 540s（12-18：外层预算 600s，内层留 60s 余量；原 600s 会与外层撞线）"""
    seen = {}
    class FakeAdapter:
        async def run(self, task, **kw):
            seen.update(kw)
            return AgentResult(status="ok", answer="x")
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert seen.get("timeout_s") == 540

async def test_reflection_timeout_opt_capped_at_600(conn):
    """opts 可调低，但上限锁死 540s（不超过外层 600s 预算）"""
    seen = {}
    class FakeAdapter:
        async def run(self, task, **kw):
            seen.update(kw)
            return AgentResult(status="ok", answer="x")
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    await reflector.run_reflection(conn, {"reflect_timeout_s": 9999}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert seen.get("timeout_s") == 540
    seen.clear()
    await reflector.run_reflection(conn, {"reflect_timeout_s": 120}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert seen.get("timeout_s") == 120

async def test_reflection_degraded_keeps_reason(conn):
    """降级必须留痕：findings_json 记录选手返回的 status，不得静默"""
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="timeout")
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    row = conn.execute("SELECT findings_json FROM reflections").fetchone()
    assert "degraded_reason" in row["findings_json"]
    assert "timeout" in row["findings_json"]


def test_reflect_task_has_daily_three_questions():
    """每日三问注入提示词（北极星配套视角校准，2026-12-10）"""
    assert "每日三问" in reflector.REFLECT_TASK
    assert "堆熵" in reflector.REFLECT_TASK
    assert "多兜住一类失败" in reflector.REFLECT_TASK
    assert "可验证的确定性" in reflector.REFLECT_TASK


async def test_push_includes_proposals_beyond_500(conn):
    """推送不能被 500 字截断吃掉提案：摘要 + 改进提案全文（12-16 反思提案在 500 字外）。"""
    pushed = []
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pushed.append(t)

    long_intro = "## 做对了什么\n" + "评测链路正常。" * 120  # > 500 字的开场白
    note = (long_intro + "\n\n## 改进提案\n"
            "1. 提案甲：worklog 缺失告警\n2. 提案乙：judge 欠账体检\n")

    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer=note)

    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert pushed, "必须推送"
    text = pushed[0]
    assert "改进提案" in text
    assert "提案甲：worklog 缺失告警" in text
    assert "提案乙：judge 欠账体检" in text


async def test_push_without_proposals_keeps_summary_only(conn):
    pushed = []
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pushed.append(t)

    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer="## 做对了什么\n简单几句结论。")

    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert pushed and "简单几句结论" in pushed[0]
    assert "改进提案" not in pushed[0]

async def test_push_summary_not_truncated_at_500(conn):
    """推送摘要上限放宽：1500 字左右的正文应完整保留（飞书 hermes 通道自动分片）。"""
    pushed = []
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pushed.append(t)
    tail_marker = "第一千五百字附近的标记"
    intro = "## 做对了什么\n" + ("数据条目。" * 300) + tail_marker
    note = intro + "\n\n## 改进提案\n1. 提案甲\n"
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer=note)
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert tail_marker in pushed[0]
    assert "提案甲" in pushed[0]
import json
from hub import reflector
from hub.adapters import AgentResult

async def test_reflection_saves_writes_pushes(conn):
    calls, pushed = [], []
    async def fake_exec(cmd):
        calls.append(cmd); return 0, "", ""
    async def fake_push(t):
        pushed.append(t)
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer="做对了：评测链路上线")
    r = await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                       executor=fake_exec, push=fake_push)
    assert r["degraded"] is False and r["vault"] is True
    row = conn.execute("SELECT period,findings_json FROM reflections").fetchone()
    assert row["period"].startswith("daily:")
    assert "评测链路上线" in row["findings_json"]
    assert pushed and len(calls) == 1

async def test_reflection_degraded_template(conn):
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="timeout")
    r = await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                       executor=fake_exec, push=fake_push)
    assert r["degraded"] is True
    row = conn.execute("SELECT findings_json FROM reflections").fetchone()
    assert "降级" in row["findings_json"]

async def test_reflection_timeout_default_600(conn):
    """默认超时 540s（12-18：外层预算 600s，内层留 60s 余量；原 600s 会与外层撞线）"""
    seen = {}
    class FakeAdapter:
        async def run(self, task, **kw):
            seen.update(kw)
            return AgentResult(status="ok", answer="x")
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert seen.get("timeout_s") == 540

async def test_reflection_timeout_opt_capped_at_600(conn):
    """opts 可调低，但上限锁死 540s（不超过外层 600s 预算）"""
    seen = {}
    class FakeAdapter:
        async def run(self, task, **kw):
            seen.update(kw)
            return AgentResult(status="ok", answer="x")
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    await reflector.run_reflection(conn, {"reflect_timeout_s": 9999}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert seen.get("timeout_s") == 540
    seen.clear()
    await reflector.run_reflection(conn, {"reflect_timeout_s": 120}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert seen.get("timeout_s") == 120

async def test_reflection_degraded_keeps_reason(conn):
    """降级必须留痕：findings_json 记录选手返回的 status，不得静默"""
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="timeout")
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pass
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    row = conn.execute("SELECT findings_json FROM reflections").fetchone()
    assert "degraded_reason" in row["findings_json"]
    assert "timeout" in row["findings_json"]


def test_reflect_task_has_daily_three_questions():
    """每日三问注入提示词（北极星配套视角校准，2026-12-10）"""
    assert "每日三问" in reflector.REFLECT_TASK
    assert "堆熵" in reflector.REFLECT_TASK
    assert "多兜住一类失败" in reflector.REFLECT_TASK
    assert "可验证的确定性" in reflector.REFLECT_TASK


async def test_push_includes_proposals_beyond_500(conn):
    """推送不能被 500 字截断吃掉提案：摘要 + 改进提案全文（12-16 反思提案在 500 字外）。"""
    pushed = []
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pushed.append(t)

    long_intro = "## 做对了什么\n" + "评测链路正常。" * 120  # > 500 字的开场白
    note = (long_intro + "\n\n## 改进提案\n"
            "1. 提案甲：worklog 缺失告警\n2. 提案乙：judge 欠账体检\n")

    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer=note)

    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert pushed, "必须推送"
    text = pushed[0]
    assert "改进提案" in text
    assert "提案甲：worklog 缺失告警" in text
    assert "提案乙：judge 欠账体检" in text


async def test_push_without_proposals_keeps_summary_only(conn):
    pushed = []
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pushed.append(t)

    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer="## 做对了什么\n简单几句结论。")

    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert pushed and "简单几句结论" in pushed[0]
    assert "改进提案" not in pushed[0]

async def test_push_summary_not_truncated_at_500(conn):
    """推送摘要上限放宽：1500 字左右的正文应完整保留（飞书 hermes 通道自动分片）。"""
    pushed = []
    async def fake_exec(cmd): return 0, "", ""
    async def fake_push(t): pushed.append(t)
    tail_marker = "第一千五百字附近的标记"
    intro = "## 做对了什么\n" + ("数据条目。" * 300) + tail_marker
    note = intro + "\n\n## 改进提案\n1. 提案甲\n"
    class FakeAdapter:
        async def run(self, task, **kw):
            return AgentResult(status="ok", answer=note)
    await reflector.run_reflection(conn, {}, adapter=FakeAdapter(),
                                   executor=fake_exec, push=fake_push)
    assert tail_marker in pushed[0]
    assert "提案甲" in pushed[0]


def test_reflector_binds_m4_minimax_by_default():
    """反思默认绑 MiniMax-M4/minimax-cn（dev 日常= qwen4-max，不与反思共用默认）。"""
    from hub import reflector
    a = reflector._build_adapter({})
    assert a.model == "MiniMax-M4"
    assert a.provider == "minimax-cn"


def test_reflector_model_provider_overridable_by_opts():
    from hub import reflector
    a = reflector._build_adapter({"reflect_model": "qwen4-max",
                                  "reflect_provider": "alibaba-token-plan-cn"})
    assert a.model == "qwen4-max"
    assert a.provider == "alibaba-token-plan-cn"
    b = reflector._build_adapter({"reflect_model": "", "reflect_provider": ""})
    assert b.model is None and b.provider is None
