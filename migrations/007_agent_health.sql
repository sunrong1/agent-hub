-- 2026-12-08: 跨机存活探测（hub 监控 claw / Reflection Agent 宿主）
-- 故障解耦由 hub 承担：claw 宕机时告警必须走独立出口（dev 飞书），不能走 claw 微信。
CREATE TABLE IF NOT EXISTS agent_health (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    alive INTEGER NOT NULL,
    detail TEXT,
    fail_streak INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_agent_health_agent_id ON agent_health(agent, id);
