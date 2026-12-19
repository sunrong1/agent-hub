import hub.plans as pl
from hub import plans


def _seed_local(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks','[]')")
    conn.commit()
    plans.save_plan(conn, "2026-12-11", {"fixed_blocks": [], "tasks": [{"title": "投递NVIDIA", "start": "08:00"}]})


def _fake_executor_factory(calls):
    async def fake_executor(cmd):
        calls.append(cmd)
        class P:
            returncode = 0
            async def wait(self): return 0
        return P()
    return fake_executor


async def test_repeat_approve_no_duplicate_notify(conn):
    """12-17 修：重复调用 approve_and_push（already_approved）不得再发飞书通知。

    事故复盘 12-17 早上：开发链路验证时对唯一 approved 的 12-13 重复调用
    approve_and_push，DB 幂等（already_approved）但通知不幂等，飞书被轰炸多条
    「明日计划已批准生效」。规则：重复批准只改返回值，不产生任何外部副作用。
    """
    _seed_local(conn)
    calls = []
    fake = _fake_executor_factory(calls)
    r1 = await plans.approve_and_push(conn, "2026-12-11", ssh_host="root@claw.test", executor=fake)
    assert r1["status"] == "approved" and r1["notified"]
    feishu_after_first = len([c for c in calls if "feishu" in " ".join(c)])
    assert feishu_after_first == 1
    r2 = await plans.approve_and_push(conn, "2026-12-11", ssh_host="root@claw.test", executor=fake)
    assert r2["status"] == "already_approved"
    assert r2.get("duplicate") is True
    assert r2["notified"] is False, "重复批准不得再发飞书通知"
    feishu_after_second = len([c for c in calls if "feishu" in " ".join(c)])
    assert feishu_after_second == feishu_after_first, "重复批准不得新增任何飞书发送命令"
