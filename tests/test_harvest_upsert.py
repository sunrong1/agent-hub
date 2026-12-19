"""Harvest 快照 UPSERT（task 维度版）：键=session:model:provider:base_url:task。

上游 session_model_usage 主键6列：(session,model,billing_provider,billing_base_url,
billing_mode,task)。同 session+model 多行是【合法 task 分桶】(主任务/compression/
background_review...)各自独立累计，不是同值的多次快照。
旧键 session:model:last_seen 靠 last_seen 偶然区分了桶，但混入了同桶历史快照残留。
正确修法：把 task/base_url 纳入 USAGE_FIELDS 和键，同桶 UPSERT 覆盖。
"""
import sqlite3
import json
from hub import harvest

COLS = ("session_id TEXT, model TEXT, billing_provider TEXT, billing_base_url TEXT, "
        "billing_mode TEXT, task TEXT, input_tokens INT, output_tokens INT, "
        "estimated_cost_usd REAL, cost_status TEXT, last_seen INT")


def _mkdb(path, rows):
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE session_model_usage (%s)" % COLS)
    for r in rows:
        c.execute("INSERT INTO session_model_usage VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (r["session_id"], r["model"], r.get("provider", "minimax-cn"),
                   r.get("base_url", "https://api.minimaxi.com/v1"),
                   r.get("mode", ""), r.get("task", ""),
                   r["tokens"], r.get("out", 3), 0.0, "unknown", r["ts"]))
    c.commit(); c.close()
    return path


def test_legal_task_buckets_are_preserved(conn, tmp_path):
    """核心：同一 session+model 的 3 个 task 桶各自保留，不被合并覆盖。"""
    p = _mkdb(str(tmp_path / "s.db"), [
        {"session_id": "s1", "model": "M3", "task": "", "tokens": 100, "ts": 1000},
        {"session_id": "s1", "model": "M3", "task": "compression", "tokens": 50, "ts": 1001},
        {"session_id": "s1", "model": "M3", "task": "background_review", "tokens": 20, "ts": 1002},
    ])
    n = harvest.harvest_hermes(conn, p)
    assert n == 3
    rows = conn.execute("SELECT source_ref, prompt_tokens FROM model_calls ORDER BY source_ref").fetchall()
    assert len(rows) == 3
    assert {r["prompt_tokens"] for r in rows} == {100, 50, 20}
    # 三个桶的 task 必须体现在键里（base_url 含冒号，不能数冒号）
    refs = [r["source_ref"] for r in rows]
    assert "compression" in refs[0] or any("compression" in x for x in refs)
    assert any("background_review" in x for x in refs)


def test_same_bucket_refresh_upserts(conn, tmp_path):
    """同一 task 桶的累计快照刷新 → 覆盖，不插新行，SUM 不翻倍。"""
    p = _mkdb(str(tmp_path / "s.db"), [
        {"session_id": "s1", "model": "M3", "task": "", "tokens": 100, "ts": 1000},
    ])
    harvest.harvest_hermes(conn, p)
    c = sqlite3.connect(p)
    c.execute("UPDATE session_model_usage SET input_tokens=200, last_seen=2000")
    c.commit(); c.close()
    harvest.harvest_hermes(conn, p)
    rows = conn.execute("SELECT source_ref, prompt_tokens FROM model_calls").fetchall()
    assert len(rows) == 1
    assert rows[0]["prompt_tokens"] == 200
    assert conn.execute("SELECT SUM(prompt_tokens) FROM model_calls").fetchone()[0] == 200


def test_idempotent_same_data(conn, tmp_path):
    """完全相同数据重复收割 → 幂等，返回 0。"""
    p = _mkdb(str(tmp_path / "s.db"), [
        {"session_id": "s1", "model": "M3", "task": "", "tokens": 100, "ts": 1000},
    ])
    assert harvest.harvest_hermes(conn, p) == 1
    assert harvest.harvest_hermes(conn, p) == 0


def test_different_base_url_is_separate_bucket(conn, tmp_path):
    """不同 base_url（同一 model）是不同桶，不合并。"""
    p = _mkdb(str(tmp_path / "s.db"), [
        {"session_id": "s1", "model": "M3", "task": "", "tokens": 100,
         "base_url": "https://a/v1", "ts": 1000},
        {"session_id": "s1", "model": "M3", "task": "", "tokens": 200,
         "base_url": "https://b/v1", "ts": 1000},
    ])
    harvest.harvest_hermes(conn, p)
    assert conn.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0] == 2


def test_span_follows_upsert(conn, tmp_path):
    """快照更新时 Phoenix span 的 token 同步覆盖。"""
    p = _mkdb(str(tmp_path / "s.db"), [
        {"session_id": "s1", "model": "M3", "task": "", "tokens": 100, "ts": 1000},
    ])
    harvest.harvest_hermes(conn, p)
    c = sqlite3.connect(p)
    c.execute("UPDATE session_model_usage SET input_tokens=200, last_seen=2000")
    c.commit(); c.close()
    harvest.harvest_hermes(conn, p)
    sp = conn.execute("SELECT gen_ai_input_tokens, attrs_json FROM spans "
                      "WHERE name='hub.harvest'").fetchall()
    assert len(sp) == 1
    assert sp[0]["gen_ai_input_tokens"] == 200
    attrs = json.loads(sp[0]["attrs_json"])
    assert attrs["hub.source_ref"].startswith("s1:M3:")
