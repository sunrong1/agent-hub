"""AI 情报周报：近7天条目清单 + MiniMax 摘要（失败降级标题清单），经 Hermes 推飞书。"""
import asyncio
import os

import httpx


async def build_digest(conn, summarizer=None):
    rows = conn.execute(
        "SELECT title,url FROM ingest_items "
        "WHERE fetched_at >= datetime('now','-7 days') ORDER BY id DESC LIMIT 30").fetchall()
    if not rows:
        return "[AI情报] 本周无新条目"
    listing = "\n".join(f"- {r['title']} ({r['url']})" for r in rows)
    summary = None
    if summarizer:
        try:
            summary = await summarizer(listing)
        except Exception:
            summary = None
    head = summary or "（摘要不可用，仅标题清单）"
    return "[AI情报周报]\n" + head + "\n" + listing


def make_minimax_summarizer(api_key, base_url, model, transport=None):
    async def summarize(listing):
        payload = {"model": model, "max_tokens": 400, "messages": [
            {"role": "system",
             "content": "用中文3句话总结以下AI情报清单的要点，并指出对AI Agent生产化/Harness工程师求职者的价值。"},
            {"role": "user", "content": listing[:6000]}]}
        # 2026-12-09：MiniMax-M3.1-Flash 默认 effort=max（思考最贵）；显式降档省 token。
        effort = os.environ.get("MINIMAX_EFFORT", "medium")
        if effort:
            payload["reasoning_effort"] = effort
        async with httpx.AsyncClient(transport=transport, timeout=60) as client:
            r = await client.post(f"{base_url}/chat/completions", json=payload,
                                  headers={"Authorization": f"Bearer {api_key}"})
            return r.json()["choices"][0]["message"]["content"].strip()
    return summarize


async def push_digest(conn, opts, executor=None, summarizer=None):
    text = (await build_digest(conn, summarizer))[:1800]

    async def _exec(cmd):
        p = await asyncio.create_subprocess_exec(*cmd)
        await p.wait()
        return p

    executor = executor or _exec
    await executor([opts.get("hermes_cli", "/root/.local/bin/hermes"),
                    "send", "--to", "feishu", text])
    return text
