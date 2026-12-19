#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""second_opinion.py —— MiniMax-M4 对本周反思做第二意见交叉审阅（BENEFITS #9）。

人工触发运行（交互式条款合规）：
  cd /opt/hub && venv/bin/python3 tools/second_opinion.py [--days 7]
输出: out/second-opinion-<date>.md
"""
import argparse
import json
import os
import sqlite3
import sys
import urllib.request
from datetime import datetime, timedelta

DB = os.environ.get("HUB_DB", "/opt/hub/hub.db")
API = os.environ.get("MINIMAX_BASE_URL", "https://api.minimaxi.com/v1") + "/chat/completions"


def load_key() -> str:
    for line in open("/opt/hub/.env"):
        if line.startswith("MINIMAX_API_KEY="):
            return line.strip().split("=", 1)[1]
    return os.environ.get("MINIMAX_API_KEY", "")


def collect(days: int) -> str:
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    conn = sqlite3.connect(DB)
    rows = conn.execute(
        "select period, findings_json, proposals_json, status, created_at "
        "from reflections where created_at >= ? order by created_at", (since,)).fetchall()
    if not rows:
        return "（近 %d 天无反思记录）" % days
    parts = []
    for period, findings, proposals, status, created in rows:
        parts.append("## 反思 %s（%s, status=%s）\n发现: %s\n提案: %s" % (
            period, created, status, findings, proposals))
    return "\n\n".join(parts)


def review(text: str) -> str:
    prompt = (
        "你是独立第二意见审阅者。以下是一个个人 AI 基建系统（PAOS）本周的反思记录"
        "（findings 为发现，proposals 为提案台账）。请交叉审阅：1) 指出单一视角可能存在的"
        "盲区或自我美化；2) 找出发现之间的矛盾或数据口径不一致；3) 对 pending 提案给出你的"
        "优先级建议与理由；4) 给 1 条本周最值得做的加固动作。中文输出，总长 400 字以内，"
        "直接给结论不带客套。\n\n" + text)
    body = json.dumps({
        "model": "MiniMax-M4",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.3,
    }).encode()
    req = urllib.request.Request(API, data=body, headers={
        "Authorization": "Bearer " + load_key(), "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        data = json.loads(r.read())
    return data["choices"][0]["message"]["content"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    material = collect(args.days)
    print("=== 送审材料（%d 字）===" % len(material))
    try:
        report = review(material)
    except Exception as exc:
        sys.exit("审阅失败: %r" % exc)
    out_dir = "/opt/hub/out"
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "second-opinion-%s.md" % datetime.now().strftime("%Y%m%d"))
    with open(out, "w", encoding="utf-8") as f:
        f.write("# MiniMax-M4 第二意见（%s）\n\n## 送审材料\n\n%s\n\n## 审阅报告\n\n%s\n"
                % (datetime.now().isoformat(), material, report))
    print(report)
    print("\n已保存: %s" % out)


if __name__ == "__main__":
    main()
