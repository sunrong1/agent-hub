-- 011 L4 事实层：投影台账。
-- 投影 = 权威源（hub.db）派生出的外部副本（如 claw:/root/today-plan.txt）。
-- 每行记录「最近一次写入的权威源内容 hash」与「最近一次校验是否漂移」，
-- 让「投影是否等于权威源」成为可查询、可告警的事实，而不是靠人早上发现。
CREATE TABLE IF NOT EXISTS projection_state (
    id              TEXT PRIMARY KEY,       -- 投影 id，对应 projections.PROJECTIONS
    target          TEXT NOT NULL,          -- 逻辑目标，如 claw:/root/today-plan.txt
    source          TEXT NOT NULL,          -- 权威源声明（审计用）
    content_hash    TEXT,                   -- 最近一次成功写入内容的 sha256 前 16 位
    content_bytes   INTEGER,
    last_written_at TEXT,
    last_ok         INTEGER DEFAULT 0,      -- 1=最近一次写入成功 0=失败
    last_error      TEXT,
    verified_at     TEXT,                   -- 最近一次逐字节校验时间
    drift           INTEGER DEFAULT 0       -- 1=最近一次校验发现远端与权威源不一致
);
