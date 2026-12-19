-- 2026-12-08: 调度可观测（ChatGPT 方案 P0：Scheduler 可靠性）
-- 背景：12-06~12-08 调度器静默两天，事后翻 journal 才发现周期任务停摆。
-- 三项运行指标：last_success_at / last_failure_at / missed_runs
CREATE TABLE IF NOT EXISTS scheduler_job_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    error TEXT,
    duration_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_sjr_job_started
    ON scheduler_job_runs(job_id, started_at);

CREATE TABLE IF NOT EXISTS scheduler_job_state (
    job_id TEXT PRIMARY KEY,
    last_success_at TEXT,
    last_failure_at TEXT,
    last_error TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    missed_runs INTEGER NOT NULL DEFAULT 0,
    missed_total INTEGER NOT NULL DEFAULT 0,
    total_runs INTEGER NOT NULL DEFAULT 0,
    total_failures INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- model_calls 补齐上游 hermes 已有、但此前没落库的 token 维度。
-- claw 上 cache_read 是 input 的 14 倍，只记 input/output 会严重低估成本。
ALTER TABLE model_calls ADD COLUMN cache_read_tokens INTEGER;
ALTER TABLE model_calls ADD COLUMN cache_write_tokens INTEGER;
ALTER TABLE model_calls ADD COLUMN reasoning_tokens INTEGER;
ALTER TABLE model_calls ADD COLUMN cost_status TEXT;

-- dev 侧 agent 原硬编码 'hermes'，与 spans.agent_name 口径不一致，统一为 hermes_dev。
UPDATE model_calls SET agent='hermes_dev'
    WHERE source='hermes_statedb' AND (agent IS NULL OR agent='hermes');
