import sqlite3, pytest
from hub import db as hubdb

def test_migrate_creates_eval_runs(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(eval_runs)")]
    assert "prompt_version" in cols

def test_unique_key_includes_prompt_version(conn):
    conn.execute("INSERT INTO eval_cases(title,domain,prompt) VALUES('t','job','p')")
    base = "INSERT INTO eval_runs(case_id,batch_id,agent,model,prompt_version,status) VALUES(1,'b','hermes','m',?, 'ok')"
    conn.execute(base, ("v1",))
    conn.execute(base, ("v2",))  # 同batch同agent同model换prompt版本必须可插入
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(base, ("v1",))  # 完整重复必须撞唯一键
