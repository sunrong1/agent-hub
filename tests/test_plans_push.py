import json
from hub import plans

def _seed(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks','[]')")
    conn.commit()
    plans.save_plan(conn, "2026-12-11", {"fixed_blocks": [], "tasks": [{"title": "投递NVIDIA", "start": "08:00"}]})

async def test_approve_and_push_feishu_channel(conn):
    """12-11 起计划消息统一走飞书（dev 本机 hermes send），不再发微信。"""
    _seed(conn)
    calls = []
    async def fake_executor(cmd):
        calls.append(cmd)
        class P:
            returncode = 0
            async def wait(self): return 0
        return P()
    import hub.plans as pl
    r = await pl.approve_and_push(conn, "2026-12-11", ssh_host="root@claw.test", executor=fake_executor)
    assert r["status"] in ("approved", "already_approved")
    assert len(calls) == 2, "应包含文件写入+飞书推送两条命令"
    joined = " ".join(calls[1])
    assert "feishu" in joined and "投递NVIDIA" in joined
    assert "回复" in joined  # 异议批准引导语

async def test_push_failure_not_blocking(conn):
    _seed(conn)
    n = [0]
    async def fake_executor(cmd):
        n[0] += 1
        class P:
            returncode = 0 if n[0] == 1 else 1
            async def wait(self): return 0
        return P()
    import hub.plans as pl
    r = await pl.approve_and_push(conn, "2026-12-11", ssh_host="root@claw.test", executor=fake_executor)
    assert r["status"] == "approved"
