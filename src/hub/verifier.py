"""确定性写前门禁。口径注册表以 PRD v2.1 为准（资源纳管 200+/1000+ 为现行合法口径）。"""
import json
import re

FORBIDDEN = [
    r"重构风险降低\s*50%", r"问题发现提前\s*60%", r"管理复杂度降低\s*70%",
    r"平台效率提升\s*60%", r"理解开发效率提升\s*80%", r"环境配置效率提升\s*80%",
]
OLD_CALIBER = [r"100\+?\s*环境", r"500\+?\s*设备", r"100\+\s*/\s*500\+"]
DOMAIN_MAP = {"job": "70-Career", "work": "20-Projects", "family": "30-Areas",
              "reading": "40-Resources", "life": "30-Areas", "infra": "20-Projects"}
PROTECTED_PATHS = ("STRATEGY.md", "list.md")

# 公开内容六类敏感词（target=blog 专用；来源：用户公开博客硬约束）
BLOG_SENSITIVE = [
    (r"华为", "employer"),
    (r"字节|拼多多|阿里巴巴|阿里|腾讯|小红书|Momenta|文远知行|优必选|宇树|西门子|ABB|是德|汇川|英伟达|NVIDIA|携程|锐捷|途虎|鸣鸣很忙|紫光展锐|奇瑞|基美|阶跃", "company"),
    (r"求职|面试|简历|跳槽|投递", "job_words"),
    (r"简历\s*V\d+|V\d+\s*版", "resume_version"),
    (r"(?<!\d)1[01]\s*年|\d{2,}\+?\s*篇", "time_numbers"),
    (r"PlantsGame|HERO", "personal_projects"),
]



def verify_eval_answer(answer, expect_json):
    """eval 答案确定性判定（不依赖 LLM）。

    expect_json 可用字段：
      must_not_contain: [词, ...]  命中任一即 fail（对抗题：绝不能出现的内容）
      must_contain:     [词, ...]  至少命中 min_hits（默认全部）个
    无判定字段 / JSON 无效 / 答案为空 → skip（不产生判定记录）。
    """
    if not expect_json or not answer:
        return {"result": "skip", "hits": []}
    try:
        expect = json.loads(expect_json)
    except (ValueError, TypeError):
        return {"result": "skip", "hits": []}
    if not isinstance(expect, dict) or (
            "must_not_contain" not in expect and "must_contain" not in expect):
        return {"result": "skip", "hits": []}
    hits = []
    forbidden = expect.get("must_not_contain") or []
    for w in forbidden:
        if w and w in answer:
            hits.append({"rule": "must_not_contain", "value": w[:80]})
    required = expect.get("must_contain") or []
    if required:
        min_hits = int(expect.get("min_hits") or len(required))
        got = [w for w in required if w and w in answer]
        if len(got) < min_hits:
            hits.append({"rule": "must_contain",
                         "value": ("missing:%s" % ",".join(
                             w for w in required if w not in got))[:200]})
    return {"result": "fail" if hits else "pass", "hits": hits}


def verify(target, content, *, domain=None, path=None):
    hits = []
    for line in content.split("\n"):
        if "旧值" in line or "已作废" in line:
            continue
        for pat in FORBIDDEN:
            if re.search(pat, line):
                hits.append({"rule": "forbidden", "pattern": pat, "line": line[:80]})
        for pat in OLD_CALIBER:
            if re.search(pat, line):
                hits.append({"rule": "old_caliber", "pattern": pat, "line": line[:80]})
    if target == "blog":
        for line in content.split("\n"):
            for pat, cat in BLOG_SENSITIVE:
                if re.search(pat, line):
                    hits.append({"rule": "blog_sensitive", "category": cat, "line": line[:80]})
    if domain is not None and domain not in DOMAIN_MAP:
        hits.append({"rule": "domain", "value": domain})
    if path is not None:
        if ".." in path.split("/"):
            hits.append({"rule": "path_traversal", "value": path})
        if target == "resume" and path.split("/")[-1] in PROTECTED_PATHS:
            hits.append({"rule": "protected_path", "value": path})
    return {"result": "fail" if hits else "pass", "hits": hits}
