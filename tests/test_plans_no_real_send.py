"""12-17 修：测试绝不得向真实用户通道发消息。

事故复盘：test_nightly_publish.py 的 3 个 approve 测试不传 executor，
approve_and_push 回落到默认真实 executor → 真实执行
`/root/.local/bin/hermes send --to feishu` → 用户飞书被轰炸
「明日计划已批准生效」（每跑一次全量 pytest 就发 2 条）。
规则：生产通道投递必须由调用方显式传 executor，测试无 executor 即零外部副作用。
"""
import asyncio
import pytest

from hub import plans


def _seed(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks','[]')")
    conn.commit()
    plans.save_plan(conn, "2026-12-09",
                    {"fixed_blocks": [], "tasks": [{"title": "测试任务", "start": "08:00"}]})


def test_approve_and_push_no_executor_sends_nothing(conn, monkeypatch):
    """不传 executor 时，不得产生任何子进程调用（零外部副作用）"""
    _seed(conn)
    calls = []

    async def boom(cmd):
        calls.append(cmd)
        raise AssertionError("测试不得执行真实子进程：%r" % (cmd,))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", boom)
    r = asyncio.run(plans.approve_and_push(conn, "2026-12-09", "127.0.0.1:1"))
    assert r["status"] == "approved"
    assert calls == [], "不传 executor 不得拉起任何子进程"
    assert r["pushed"] is False and r["notified"] is False
    assert r.get("dry_run") is True, "必须显式标记 dry_run"


def test_approve_and_push_no_executor_marks_dry_run(conn):
    """返回值必须让调用方能区分「真投递」与「未投递」"""
    _seed(conn)
    r = asyncio.run(plans.approve_and_push(conn, "2026-12-09", "127.0.0.1:1"))
    assert r["dry_run"] is True
    assert r["notified"] is False
    assert r["push_error"] is None or "executor" in str(r["push_error"])


def test_approve_and_push_with_executor_still_pushes(conn):
    """显式传 executor（生产/测试皆可）时行为不变：真投递"""
    _seed(conn)
    calls = []

    async def fake(cmd):
        calls.append(cmd)

        class P:
            returncode = 0

            async def wait(self):
                return 0
        return P()

    r = asyncio.run(plans.approve_and_push(conn, "2026-12-09", "root@claw.test",
                                            executor=fake))
    assert r["status"] == "approved"
    assert r.get("dry_run") is False
    assert r["notified"] is True
    assert any("feishu" in " ".join(c) for c in calls)


def test_duplicate_approve_no_executor_sends_nothing(conn):
    """重复批准 + 无 executor：仍零副作用"""
    _seed(conn)
    asyncio.run(plans.approve_and_push(conn, "2026-12-09", "127.0.0.1:1"))
    calls = []

    async def boom(cmd):
        calls.append(cmd)
        raise AssertionError("重复批准不得拉起子进程")

    r = asyncio.run(plans.approve_and_push(conn, "2026-12-09", "127.0.0.1:1", executor=boom))
    assert r["status"] == "already_approved"
    assert r["duplicate"] is True
    assert calls == []
