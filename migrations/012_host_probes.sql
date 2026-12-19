-- 012 基础设施主机探针（game 等非 agent 宿主）。
-- 与 agent_health 分开：agent_health 是 hermes 运行时心跳（控制台 Agent 中心），
-- host_probes 是基础设施节点探针（控制台基础设施面板），语义不同不混表。
CREATE TABLE IF NOT EXISTS host_probes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    host TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    alive INTEGER NOT NULL,
    detail TEXT,
    fail_streak INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_host_probes_host_id ON host_probes(host, id);
