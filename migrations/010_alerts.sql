-- 2026-12-14 L5 观测层：告警投递台账
-- 背景（12-14 实测）：weekly_report 周日晚 23:10 因微信会话过期失败，
-- scheduler_job_runs 里有完整 error 记录，但 consecutive_failures=1 未达
-- 告警阈值 2 —— 而周报一周一次，等于要两周后才告警，实际是「永久静默」。
-- 同一天还发现 _notify 内部 except Exception 只 log.exception，
-- 告警通道自身失败（token 失效 / 网络断）会让所有告警凭空消失。
--
-- 本表的意义：让「告警是否真的送达」成为可查事实，而不是日志里的一句 exception。
-- watchdog 作业巡检 delivered=0 的记录 → 告警通道坏了也能被发现（两级结构，
-- 告警失败不再触发新告警，避免递归风暴）。
CREATE TABLE IF NOT EXISTS alert_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    level TEXT NOT NULL,              -- critical / warning / info
    source TEXT NOT NULL,             -- job:<id> / watchdog / health / manual
    dedup_key TEXT,                   -- 去重键；冷却期内同键不重复发送
    title TEXT NOT NULL,
    body TEXT,
    channels TEXT,                    -- 尝试过的通道，逗号分隔
    delivered INTEGER NOT NULL,       -- 1 = 至少一个通道成功
    error TEXT                        -- 全部失败时的原因摘要
);
CREATE INDEX IF NOT EXISTS idx_alert_log_created ON alert_log(created_at);
CREATE INDEX IF NOT EXISTS idx_alert_log_undelivered ON alert_log(delivered, created_at);
