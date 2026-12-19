"""Prompt 外置：单一事实源 <repo>/prompts/*.md。缺失即抛错，不静默降级。
个人化内容经 HUB_PERSONAL_DIR 环境注入，不进公开模板。
"""
import pytest

from hub import prompts


def test_load_returns_content(tmp_path, monkeypatch):
    (tmp_path / "x.md").write_text("你好{v}", encoding="utf-8")
    monkeypatch.setenv("HUB_PROMPTS_DIR", str(tmp_path))
    assert prompts.load("x") == "你好{v}"


def test_load_strips_one_trailing_newline(tmp_path, monkeypatch):
    (tmp_path / "x.md").write_text("a\n", encoding="utf-8")
    monkeypatch.setenv("HUB_PROMPTS_DIR", str(tmp_path))
    assert prompts.load("x") == "a"


def test_missing_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_PROMPTS_DIR", str(tmp_path))
    with pytest.raises(FileNotFoundError):
        prompts.load("nope")


def test_repo_prompts_exist_and_placeholders_intact():
    j = prompts.load("judge_system")
    r = prompts.load("reflect_task")
    p = prompts.load("plan_task")
    assert "评测裁判" in j
    assert "{north_star}" in r and "{prior_proposals}" in r and "{stats}" in r
    assert "{date}" in p and "{weekday}" in p and "{user_profile}" in p


def test_coach_canonical_exists():
    c = prompts.load("coach")
    assert "北极星" in c and "rubric" in c
    assert "{coach_profile}" in c


def test_modules_use_loader():
    from hub import judge, reflector, nightly
    assert judge.JUDGE_SYSTEM == prompts.load("judge_system")
    assert reflector.REFLECT_TASK == prompts.load("reflect_task")
    assert nightly.PLAN_TASK == prompts.load("plan_task")


def test_load_personal_from_env(tmp_path, monkeypatch):
    (tmp_path / "plan_profile.md").write_text("我是个人档案\n", encoding="utf-8")
    monkeypatch.setenv("HUB_PERSONAL_DIR", str(tmp_path))
    assert prompts.load_personal("plan_profile") == "我是个人档案"


def test_load_personal_missing_returns_default(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_PERSONAL_DIR", str(tmp_path))
    assert prompts.load_personal("nope", default="D") == "D"


def test_render_personal_replaces_placeholder(tmp_path, monkeypatch):
    (tmp_path / "coach_profile.md").write_text("PROFILE\n", encoding="utf-8")
    monkeypatch.setenv("HUB_PERSONAL_DIR", str(tmp_path))
    out = prompts.render_personal("头\n{coach_profile}\n尾", "coach_profile", "coach_profile")
    assert out == "头\nPROFILE\n尾"


def test_render_personal_no_placeholder_noop(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_PERSONAL_DIR", str(tmp_path))
    assert prompts.render_personal("无占位符", "coach_profile", "coach_profile") == "无占位符"


def test_plan_template_formats_with_injected_profile():
    p = prompts.load("plan_task")
    out = p.format(date="2026-01-01", weekday="四", fixed="[]", stats="{}",
                   north_star="N", directives="D", company_digest="C",
                   user_profile="MY_PROFILE")
    assert "MY_PROFILE" in out and "{user_profile}" not in out


def test_public_templates_contain_no_personal_data():
    """公开模板不得含个人内容。

    通用黑名单内置；项目特有的敏感词表放 $HUB_PERSONAL_DIR/guard_terms.txt
    （环境注入，不入库；缺失时只跑内置通用项）。
    """
    banned = ["sunrong.site", "/root/repos/", "ssh ", "100 万", "100万",
              "STRATEGY.md", "投递记录", "@"]
    terms = prompts.personal_dir() / "guard_terms.txt"
    if terms.is_file():
        banned += [x.strip() for x in terms.read_text(encoding="utf-8").splitlines()
                   if x.strip()]
    for name in ("coach", "plan_task", "reflect_task", "judge_system"):
        t = prompts.load(name)
        for b in banned:
            assert b not in t, "%s 模板含个人内容: %s" % (name, b)
