"""LLM-as-judge：qwen4-max 主判。解析失败重试一次后 judge_error 转人工。"""
import os
import json

import httpx

from hub import prompts

JUDGE_SYSTEM = prompts.load("judge_system")


def _extract_json(text: str) -> str:
    """推理模型把预算花在 reasoning_content 上时，尝试从尾部捞出 JSON 对象。"""
    if not text:
        return ""
    import re
    cands = re.findall(r"\{[^{}]*\}", text)
    for c in reversed(cands):
        if '"scores"' in c:
            return c
    return ""


async def judge_answer(task, expect, answer, *, api_key, base_url, model,
                       transport=None, timeout_s=60, max_tokens=2000):
    # max_tokens 要给推理模型留思考预算：300 会让 content 为空(finish_reason=length)
    payload = {"model": model, "max_tokens": max_tokens, "messages": [
        {"role": "system", "content": JUDGE_SYSTEM},
        {"role": "user", "content": f"题目：{task}\n评分要点：{expect}\n选手答案：{answer}"}]}
    # 2026-12-09 实测结论：这里**不能**加阿里云 cache_control。
    # 阿里云显式缓存最小前缀 1024 token，而本判分请求的 prompt 只有 289~602 token
    # → cache_creation_input_tokens=0，缓存根本建不起来，加了只是白加。
    # MiniMax 侧走服务端自动缓存（usage 里 cached_tokens 有命中），也不需要显式标记。
    # 2026-12-09：给 MiniMax 与 Qwen 系列都降 effort（默认档最贵）。
    # 实测两家都接受 reasoning_effort：MiniMax-M3/M3.1-Flash 与 qwen3.8-max 均 200。
    if str(model).lower().startswith(("minimax", "qwen")):
        effort = os.environ.get("MINIMAX_EFFORT", "medium")
        if effort:
            payload["reasoning_effort"] = effort
    async with httpx.AsyncClient(transport=transport, timeout=timeout_s) as client:
        for attempt in range(2):
            try:
                resp = await client.post(
                    f"{base_url}/chat/completions", json=payload,
                    headers={"Authorization": f"Bearer {api_key}"})
                msg = resp.json()["choices"][0]["message"]
                content = (msg.get("content") or "").strip()
                if not content:
                    content = _extract_json(msg.get("reasoning_content") or "")
                if not content:
                    raise ValueError("empty_content(finish=%s)" % (
                        resp.json()["choices"][0].get("finish_reason")))
                scores = json.loads(content)["scores"]
                if not isinstance(scores, list):
                    raise ValueError("scores not list")
                return {"status": "ok", "scores": scores}
            except Exception:
                if attempt == 0:
                    payload["messages"].append({"role": "user", "content": "只输出JSON"})
                    continue
                return {"status": "judge_error", "scores": []}
