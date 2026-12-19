-- 013 策略参数变更台账（P1 受控自改进）：
-- 白名单调参的 propose ─ approve(生效) ─ rollback 全留痕，
-- shadow_json=历史回放结果，baseline_json/post_json=变更前后运行快照（熵账+失败率）。
CREATE TABLE IF NOT EXISTS tunable_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    old_value TEXT NOT NULL,
    new_value TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'proposed',   -- proposed | active | rejected | rolled_back
    reason TEXT,
    proposed_by TEXT NOT NULL DEFAULT 'user',
    proposed_at TEXT NOT NULL,
    decided_at TEXT,
    decided_by TEXT,
    decision_note TEXT,
    applied_at TEXT,
    rolled_back_at TEXT,
    rollback_reason TEXT,
    shadow_json TEXT,
    baseline_json TEXT,
    post_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_tunable_changes_name ON tunable_changes(name, id);
