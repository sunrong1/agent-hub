from hub import verifier

def test_blog_employer_blocked():
    r = verifier.verify("blog", "我在华为工作了11年")
    assert r["result"] == "fail"

def test_blog_job_words_blocked():
    r = verifier.verify("blog", "今天分享一个面试复盘")
    assert r["result"] == "fail"

def test_blog_project_blocked():
    r = verifier.verify("blog", "PlantsGame 开发记")
    assert r["result"] == "fail"

def test_blog_desensitized_passes():
    r = verifier.verify("blog", "在多年大厂做Agent平台，十几年工程经验，几十篇技术文章")
    assert r["result"] == "pass"

def test_vault_not_affected_by_blog_rules():
    r = verifier.verify("vault", "华为面试复盘：HERO项目", domain="job")
    assert r["result"] == "pass"

def test_year_in_date_not_false_positive():
    r = verifier.verify("blog", "2010年发布的协议至今仍在用")
    assert r["result"] == "pass"

async def test_blog_write_gate_and_log(conn):
    from hub import blog
    calls = []
    async def fake_exec(cmd):
        calls.append(cmd); return 0, "", ""
    r = await blog.blog_write(conn, "t", "我在华为11年", executor=fake_exec)
    assert r["ok"] is False and calls == []
    assert conn.execute("SELECT result FROM verifier_checks WHERE target='blog'").fetchone()["result"] == "fail"
    r2 = await blog.blog_write(conn, "t", "多年大厂Agent平台经验", executor=fake_exec)
    assert r2["ok"] is True and len(calls) == 1

async def test_blog_path_follows_repo_structure(conn):
    from hub import blog
    async def fake_exec(cmd): return 0, "", ""
    r = await blog.blog_write(conn, "测试文", "多年大厂工程经验", executor=fake_exec, category="dev")
    assert r["ok"] and r["path"].startswith("src/posts/dev/")
