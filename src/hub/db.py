import pathlib
import sqlite3

# SSOT 路由（L4 事实层）：每张表的写语句只允许出现在声明的属主模块里。
# 第一个文件是属主（权威写入口）；多文件表示该表按设计可多写（须写明理由）。
# tests/test_arch.py::A8 强制：新增写点而不登记 → 红；登记了但代码没了 → 红。
TABLE_OWNERS: dict[str, tuple[tuple[str, ...], str]] = {
    "plans": (("plans.py",), "计划权威源，唯一写入口 save_plan/approve_plan"),
    "projection_state": (("projections.py",), "投影台账，唯一写出口 projections.push/verify"),
    "agent_health": (("health.py",), "claw 存活探测快照"),
    "host_probes": (("host_probe.py",), "game 等基础设施主机探针快照（与 agent_health 分表）"),
    "alert_log": (("alerting.py",), "告警投递台账，唯一出口 send/send_async"),
    "eval_runs": (("eval_runner.py",), "评测运行记录"),
    "eval_scores": (("score.py",), "评测判分结果"),
    "ingest_items": (("app.py",), "外部条目入站队列（HTTP ingest 端点唯一写者）"),
    "kv_config": (("alerting.py", "capability.py", "cost_guard.py", "engineering.py", "tunables.py"),
                  "全局小配置 KV：能力登记/告警冷却时间戳/固定时间块/动态策略参数/工程文档健康快照，按 key 各写各的"),
    "model_calls": (("harvest.py",), "用量账本，收割写入"),
    "reflections": (("reflector.py", "proposals.py"),
                    "反思主表由 reflector 写；proposals_json 是同一篇反思的派生字段，"
                    "由提案模块回写（同域，不构成第二个权威源）"),
    "scheduler_job_runs": (("scheduler_obs.py",), "作业执行流水"),
    "scheduler_job_state": (("scheduler_obs.py",), "作业状态台账"),
    "schema_version": (("db.py",), "迁移版本，只有 migrate() 写"),
    "spans": (("trace.py",), "trace 落库"),
    "tunable_changes": (("tunables.py",), "策略参数变更台账（P1 受控自改进），唯一写入口 tunables.py"),
    "verifier_checks": (("blog.py", "eval_runner.py", "identity.py", "vault.py"),
                        "准入/校验审计流水（append-only）：谁过的门禁谁落证"),
    "worklog": (("worklog.py",), "worklog 落库"),
}


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def migrate(conn: sqlite3.Connection, migrations_dir: str) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_version ("
        "version INTEGER PRIMARY KEY, "
        "applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')))"
    )
    applied = {r[0] for r in conn.execute("SELECT version FROM schema_version")}
    for p in sorted(pathlib.Path(migrations_dir).glob("*.sql")):
        ver = int(p.name.split("_")[0])
        if ver in applied:
            continue
        conn.executescript(p.read_text(encoding="utf-8"))
        conn.execute("INSERT OR IGNORE INTO schema_version(version) VALUES(?)", (ver,))
    conn.commit()
