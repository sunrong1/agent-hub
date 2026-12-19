-- 2026-12-11: 公司工作日志（行为对账闭环）
-- 背景：用户白天在公司，个人计划与公司工作分层管理。公司记录由用户经 WorkBuddy
-- 通道上报，hub 摄取后用于：
--   1) nightly_plan：公司时段只排占位块，嵌入最近日志要点（计划分层）；
--   2) nightly_reflect：公司记录 vs 个人计划 vs 北极星每日对账。
CREATE TABLE IF NOT EXISTS worklog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    log_date TEXT NOT NULL UNIQUE,
    raw_text TEXT NOT NULL,
    blocks_json TEXT,             -- 解析后的时间块 [{start,end,plan,actual,deviation}]；解析失败为 NULL
    summary TEXT,                 -- 供 prompt 嵌入的要点摘要（确定性生成，模型不得改写）
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_worklog_date ON worklog(log_date);
