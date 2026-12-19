"""Prompt 单一事实源：<repo>/prompts/*.md（git 版本管理）。

缺失即 FileNotFoundError，拒绝静默降级（任何失败必须可见）。
HUB_PROMPTS_DIR 可覆盖目录（测试用）。load 剥掉恰好一个尾部换行（编辑器约定）。
个人化片段不进公开仓库：从 HUB_PERSONAL_DIR（默认 <repo>/personal）读取，
由模板占位符（{user_profile} / {coach_profile}）在渲染时注入。
"""
import os
import pathlib

DEFAULT_DIR = pathlib.Path(__file__).resolve().parents[2] / "prompts"


def load(name: str) -> str:
    d = pathlib.Path(os.environ.get("HUB_PROMPTS_DIR") or DEFAULT_DIR)
    p = d / (name + ".md")
    if not p.is_file():
        raise FileNotFoundError("prompt 缺失: %s（拒绝静默降级）" % p)
    t = p.read_text(encoding="utf-8")
    return t[:-1] if t.endswith("\n") else t


def personal_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("HUB_PERSONAL_DIR")
                        or (DEFAULT_DIR.parent / "personal"))


def load_personal(name: str, default: str = "") -> str:
    """个人化片段（不入库）：$HUB_PERSONAL_DIR/<name>.md。

    个人档案缺失不算故障（开源模板本身可独立工作），返回 default。
    """
    p = personal_dir() / (name + ".md")
    if not p.is_file():
        return default
    t = p.read_text(encoding="utf-8")
    return t[:-1] if t.endswith("\n") else t


def render_personal(template: str, placeholder: str, name: str,
                    default: str = "") -> str:
    """把模板中的 {placeholder} 替换为个人档案内容（无占位符则原样返回）。"""
    token = "{" + placeholder + "}"
    if token not in template:
        return template
    return template.replace(token, load_personal(name, default))


def render(name: str) -> str:
    """渲染模板（注入个人档案占位符）；CLI: python -m hub.prompts coach"""
    tpl = load(name)
    tpl = render_personal(tpl, "coach_profile", "coach_profile",
                          "（未配置个人档案 coach_profile.md）")
    tpl = render_personal(tpl, "user_profile", "plan_profile",
                          "（未配置个人档案 plan_profile.md）")
    return tpl


if __name__ == "__main__":
    import sys
    print(render(sys.argv[1] if len(sys.argv) > 1 else "coach"))
