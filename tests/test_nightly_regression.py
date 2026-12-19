"""12-08 回归：hub nightly 丢计划的两个根因。

根因A（数据形态）：nightly 把 kv_config 的原始字符串塞进 prompt，
    LLM 把 fixed_blocks 写成 JSON 字符串 → save_plan 类型不匹配 → ValueError
    → agent 反复重试直到超时 → plan 永不落库。
根因B（调度窗口）：裸 AsyncIOScheduler() 的 misfire_grace_time 默认 1s，
    进程在 cron 触发点后 1 秒内重启 → job 永不补跑。
"""
import json

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from hub import nightly, plans


FIXED = [{"name": "锻炼", "start": "07:00", "end": "07:40"},
         {"name": "亲子实验", "start": "19:30", "end": "20:30"}]


def _seed_fixed(conn):
    conn.execute("INSERT OR REPLACE INTO kv_config(key,value) VALUES('fixed_blocks',?)",
                 (json.dumps(FIXED, ensure_ascii=False),))
    conn.commit()


# ---------- 根因A：fixed_blocks 形态 ----------

def test_save_plan_accepts_fixed_blocks_as_json_string(conn):
    """LLM 把 fixed_blocks 写成字符串时，应被归一化放行而不是抛错。"""
    _seed_fixed(conn)
    draft = {"fixed_blocks": json.dumps(FIXED, ensure_ascii=False),
             "tasks": [{"start": "09:00", "title": "写话术包"}], "carry_over": []}
    r = plans.save_plan(conn, "2026-12-09", draft, "hermes")
    assert r["status"] == "draft"
    row = conn.execute("SELECT draft_json FROM plans WHERE plan_date='2026-12-09'").fetchone()
    saved = json.loads(row[0])
    assert saved["fixed_blocks"] == FIXED, "落库必须归一化为规范数组"
    assert isinstance(saved["fixed_blocks"], list)


def test_save_plan_accepts_fixed_blocks_as_list(conn):
    _seed_fixed(conn)
    draft = {"fixed_blocks": FIXED, "tasks": [], "carry_over": []}
    assert plans.save_plan(conn, "2026-12-09", draft, "hermes")["status"] == "draft"


def test_save_plan_still_rejects_semantically_different_fixed_blocks(conn):
    """形态容忍 ≠ 放行乱改：真的改了时段必须仍然被拒。"""
    _seed_fixed(conn)
    bad = [{"name": "锻炼", "start": "11:00", "end": "11:40"},
           {"name": "亲子实验", "start": "19:30", "end": "20:30"}]
    with pytest.raises(ValueError, match="fixed_blocks"):
        plans.save_plan(conn, "2026-12-09", {"fixed_blocks": bad, "tasks": []}, "hermes")
    with pytest.raises(ValueError, match="fixed_blocks"):
        plans.save_plan(conn, "2026-12-09",
                        {"fixed_blocks": json.dumps(bad, ensure_ascii=False), "tasks": []},
                        "hermes")


def test_nightly_prompt_embeds_fixed_blocks_as_array_text():
    """prompt 里给 LLM 的是数组文本（[...]），不是带引号的整串。"""
    text = nightly.PLAN_TASK.format(date="2026-12-09", weekday="三",
                                    fixed=json.dumps(FIXED, ensure_ascii=False),
                                    stats="{}", north_star="测试北极星",
                                    directives="无点单", company_digest="无", user_profile="测试档案")
    assert text.count('"fixed_blocks"') == 0
    assert '[{"name": "锻炼"' in text
    assert "不能写成字符串" in text


def test_nightly_prompt_injects_personal_profile():
    """个人时段约束不写死在公开模板：由 HUB_PERSONAL_DIR 注入 {user_profile} 占位符。"""
    text = nightly.PLAN_TASK.format(date="2026-12-09", weekday="三",
                                    fixed=json.dumps(FIXED, ensure_ascii=False),
                                    stats="{}", north_star="测试北极星",
                                    directives="无点单", company_digest="无",
                                    user_profile="档案：19:30 到家后可排个人事务")
    assert "档案：19:30 到家后可排个人事务" in text
    assert "{user_profile}" not in text


def test_nightly_prompt_keeps_company_hours_off_limits():
    """12-11 计划分层：公司时段只排占位块，个人任务不得排进 09:00-18:00。"""
    text = nightly.PLAN_TASK.format(date="2026-12-09", weekday="三",
                                    fixed=json.dumps(FIXED, ensure_ascii=False),
                                    stats="{}", north_star="测试北极星",
                                    directives="无点单", company_digest="示例要点", user_profile="测试档案")
    assert "公司时段" in text and "占位块" in text
    assert "{company_digest}" not in text, "占位符必须被替换"


def test_nightly_default_timeout_is_not_240():
    """240s 实测不够（CLI 被 kill 在 240.1s）。12-18 收到 540s（外层预算 600s）。"""
    import inspect
    src = inspect.getsource(nightly.generate_plan)
    assert "nightly_timeout_s" in src
    assert "540" in src


# ---------- 根因B：misfire 窗口 ----------

def test_scheduler_has_wide_misfire_grace_time():
    """必须启动 scheduler 才能读到真实值：job_defaults 在 _real_add_job 时才落到 job 上。"""
    import asyncio

    from hub.service import build_scheduler

    async def _check():
        s = build_scheduler(None, "/tmp/x", {"nightly_catchup": False})
        s.start()
        try:
            return s.get_job("nightly_plan").misfire_grace_time
        finally:
            s.shutdown(wait=False)

    grace = asyncio.run(_check())
    assert grace >= 3600, f"misfire_grace_time={grace} 秒太小，重启即丢任务"


def test_nightly_plan_job_is_scheduled_at_2200():
    """夜间阶梯：计划生成挪到 22:00（阿里云 Token Plan 4 折窗口 22:00-08:00）。"""
    from hub.service import build_scheduler
    s = build_scheduler(None, "/tmp/x", {"nightly_catchup": False})
    job = s.get_job("nightly_plan")
    assert job is not None
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert fields.get("hour") == "22"
    assert fields.get("minute") == "0"


def test_startup_catchup_job_exists():
    """进程在 21:30 下线时 misfire 无效，必须有启动补跑 job。"""
    from hub.service import build_scheduler
    s = build_scheduler(None, "/tmp/x", {"nightly_catchup": False})
    assert s.get_job("nightly_plan_catchup") is not None, \
        "缺少启动补跑 job：服务在 21:30 下线后永远不会生成计划"


def test_apscheduler_default_misfire_is_one_second():
    """锁定事实：APScheduler 默认 misfire_grace_time 是 1 秒。"""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    s = AsyncIOScheduler()
    assert s._job_defaults.get("misfire_grace_time", 1) == 1


def test_nightly_prompt_requires_not_do_per_task():
    """12-12 采纳 Hermes 提案：每个任务必须写明「不做：X」，答不出不算树干（取舍清单）。"""
    text = nightly.PLAN_TASK.format(date="2026-12-09", weekday="三",
                                    fixed=json.dumps(FIXED, ensure_ascii=False),
                                    stats="{}", north_star="测试北极星",
                                    directives="无点单", company_digest="无", user_profile="测试档案")
    assert "不做：" in text and "树干" in text
