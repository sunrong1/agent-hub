from hub import verifier

def test_old_caliber_blocked():
    r = verifier.verify("resume", "管理100+环境 / 500+设备")
    assert r["result"] == "fail"

def test_current_caliber_passes():
    r = verifier.verify("resume", "管理200+环境 / 1000+设备，节省80人时/月")
    assert r["result"] == "pass"

def test_forbidden_percent_blocked():
    r = verifier.verify("resume", "重构风险降低50%，平台效率提升60%")
    assert r["result"] == "fail" and len(r["hits"]) >= 2

def test_old_value_marked_line_exempt():
    r = verifier.verify("vault", "100+环境/500+设备（旧值·已作废）")
    assert r["result"] == "pass"

def test_bad_domain_rejected():
    r = verifier.verify("vault", "内容", domain="hacking")
    assert r["result"] == "fail"

def test_path_traversal_rejected():
    r = verifier.verify("vault", "内容", domain="job", path="../../etc/passwd")
    assert r["result"] == "fail"

def test_strategy_protected():
    r = verifier.verify("resume", "内容", path="STRATEGY.md")
    assert r["result"] == "fail"
