"""2026-12-11: worklog 存储层测试——往返/UPSERT/容错解析/确定性摘要。"""
import json

from hub import worklog


RAW = """| 时间 | 计划 | 实际 | 偏差 / 原因 |
| ---- | ---- | ---- | ---- |
| 09:00-10:30 | RNN和词嵌入 | 0.6h | 用户方案需求讨论-HERO AI应用 |
| 10:30-12:00 | 学习AI Session管理 | 0.4h | 买了workbuddy花了半小时 |
| 16:40-17:30 | 周会，团队任务管理 | 0.8h | 无 |"""


def test_save_and_get_roundtrip(conn):
    r = worklog.save_worklog(conn, "2026-12-11", RAW)
    assert r["ok"] and r["blocks"] == 3
    row = worklog.get_worklog(conn, "2026-12-11")
    assert row["raw_text"] == RAW
    assert len(json.loads(row["blocks_json"])) == 3
    assert "HERO AI应用" in row["summary"]


def test_upsert_overwrites_same_date(conn):
    worklog.save_worklog(conn, "2026-12-11", RAW)
    worklog.save_worklog(conn, "2026-12-11", RAW + "\n| 18:00-18:40 | 地铁审视PAOS | | |")
    rows = conn.execute("SELECT COUNT(*) FROM worklog").fetchone()[0]
    assert rows == 1, "同日重报必须覆盖而非新增"
    row = worklog.get_worklog(conn, "2026-12-11")
    assert "地铁审视PAOS" in row["summary"]


def test_parse_blocks_tolerates_plain_text(conn):
    """非表格的自由文本：不解析也不阻断，raw 落库、summary 降级为前 300 字。"""
    r = worklog.save_worklog(conn, "2026-12-12", "今天开会，没有时间块。HERO 项目推进。")
    assert r["ok"] and r["blocks"] == 0
    row = worklog.get_worklog(conn, "2026-12-12")
    assert row["blocks_json"] is None
    assert "HERO 项目推进" in row["summary"]


def test_get_latest(conn):
    """12-17 修：原写死 2026-12-10，get_latest 是 7 天滚动窗口（date('now','-7 days')），
    时间一漂就必然失败（12-11 已在 test_nightly_oksaved 修过同款硬编码）。
    改为相对今天计算，随时间推移恒成立。"""
    from datetime import datetime, timedelta
    today = datetime.now()
    old_day = (today - timedelta(days=10)).strftime("%Y-%m-%d")   # 超出 7 天窗口
    recent = (today - timedelta(days=1)).strftime("%Y-%m-%d")     # 窗口内
    worklog.save_worklog(conn, old_day, "| 09:00-10:00 | 太旧超出窗口 | 1h | 无 |")
    worklog.save_worklog(conn, recent, "| 09:00-10:00 | 昨日记录 | 1h | 无 |")
    latest = worklog.get_latest(conn)
    assert latest is not None, "窗口内必须有记录"
    assert latest["log_date"] == recent, "取窗口内最近一条"


def test_summary_is_deterministic(conn):
    """summary 由 make_summary 确定性生成，不含模型改写空间。"""
    blocks = worklog.parse_blocks(RAW)
    s1 = worklog.make_summary(blocks)
    s2 = worklog.make_summary(worklog.parse_blocks(RAW))
    assert s1 == s2
    assert s1.startswith("09:00-10:30")


def test_save_rejects_empty(conn):
    import pytest
    with pytest.raises(ValueError):
        worklog.save_worklog(conn, "2026-12-11", "   ")


def test_parse_blocks_handles_category_column(conn):
    """12-12 用户表格加了「类别」列（5 列），解析不得错位把类别当计划。"""
    RAW5 = """| 时间 | 类别 | 计划 | 实际 | 偏差 / 原因 |
| --- | --- | --- | --- | --- |
| 09:00-10:30 | 📚 学习成长 | 学习 transformer | 1h | 复习了embedding |
| 14:00-15:30 | 🎯 北极星核心 | HERO AI 月报 | 0.2h | 被党支部申报挤占 |"""
    blocks = worklog.parse_blocks(RAW5)
    assert len(blocks) == 2
    assert blocks[0]["plan"] == "学习 transformer", "类别列不得混入计划"
    assert blocks[1]["deviation"] == "被党支部申报挤占"
