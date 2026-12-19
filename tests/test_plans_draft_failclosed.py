"""12-17 优先级2：push_draft_for_approval 改 fail-closed + 投递原则收敛到单一 helper。

背景：今晚 22:05 只修了 approve_and_push（不传 executor = dry_run），push_draft
仍是 `executor or _run` 默认真实执行 → 任何不传 executor 的测试都会真实发飞书。
同一个坑已踩三次（12-14 projections host_default、12-17 approve_and_push、本次），
逐个函数打补丁不可持续——原则必须收敛到一处，函数只声明「我要投递」。
"""
import asyncio
import pytest

from hub import plans


def _seed(conn, date="2026-12-11"):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks','[]')")
    conn.commit()
    plans.save_plan(conn, date, {"fixed_blocks": [],
                                 "tasks": [{"title": "投递NVIDIA", "start": "08:00"}]},
                    generated_by="hermes")


# ---------------- 公共 helper：单一投递原则 ----------------

def test_resolve_executor_none_is_dry_run():
    """不传 executor → dry_run，且不给任何可执行对象"""
    ex, dry = plans.resolve_executor(None)
    assert dry is True
    assert ex is None


def test_resolve_executor_given_is_live():
    async def f(cmd): return None
    ex, dry = plans.resolve_executor(f)
    assert dry is False
    assert ex is f


# ---------------- push_draft fail-closed ----------------

def test_push_draft_no_executor_sends_nothing(conn, monkeypatch):
    _seed(conn)
    calls = []

    async def boom(cmd):
        calls.append(cmd)
        raise AssertionError("不得执行真实子进程：%r" % (cmd,))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", boom)
    r = asyncio.run(plans.push_draft_for_approval(conn, "2026-12-11", ssh_host="root@claw.test"))
    assert r["status"] == "draft"
    assert calls == [], "不传 executor 不得拉起任何子进程"
    assert r["notified"] is False, "不得伪装成已投递"
    assert r["dry_run"] is True


def test_push_draft_with_executor_still_sends(conn):
    _seed(conn)
    calls = []

    async def fake(cmd):
        calls.append(cmd)

        class P:
            returncode = 0

            async def wait(self):
                return 0
        return P()

    r = asyncio.run(plans.push_draft_for_approval(conn, "2026-12-11",
                                                  ssh_host="root@claw.test", executor=fake))
    assert r["status"] == "draft"
    assert r["notified"] is True
    assert r["dry_run"] is False
    assert len(calls) == 1 and "feishu" in " ".join(calls[0])


def test_push_draft_missing_plan_still_missing(conn):
    r = asyncio.run(plans.push_draft_for_approval(conn, "2027-01-01"))
    assert r["status"] == "missing"


# ---------------- 两个函数口径必须一致 ----------------

def test_both_pushers_share_dry_run_semantics(conn):
    """approve 与 draft 两条路必须同口径：都不接受「默认真实执行」"""
    _seed(conn, "2026-12-11")
    r1 = asyncio.run(plans.push_draft_for_approval(conn, "2026-12-11", ssh_host="root@claw.test"))
    r2 = asyncio.run(plans.approve_and_push(conn, "2026-12-11", ssh_host="root@claw.test"))
    assert r1["dry_run"] is True and r2["dry_run"] is True
    assert r1["notified"] is False and r2["notified"] is False


# ---------------- 生产调用方必须显式传 executor ----------------

def test_production_callers_pass_executor():
    """jobs 里两个调用点必须显式传 executor，否则生产静默不投递"""
    import inspect
    from hub import jobs
    for fn in (jobs.nightly_plan, jobs.nightly_plan_catchup):
        src = inspect.getsource(fn)
        assert "executor=" in src, "%s 未显式传 executor → 生产会静默 dry_run" % fn.__name__
