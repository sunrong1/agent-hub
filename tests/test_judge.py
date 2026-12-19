import json
import httpx
from hub import judge

async def test_judge_parses_scores():
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
            {"scores": [{"criterion": "success", "score": 1, "reason": "ok"}]})}}]})
    r = await judge.judge_answer("题", "要点", "答案", api_key="k",
                                 base_url="http://x/v1", model="qwen4-max",
                                 transport=httpx.MockTransport(handler))
    assert r["status"] == "ok" and r["scores"][0]["score"] == 1

async def test_judge_bad_json_retries_then_error():
    calls = {"n": 0}
    def handler(request):
        calls["n"] += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})
    r = await judge.judge_answer("题", "要点", "答案", api_key="k",
                                 base_url="http://x/v1", model="qwen4-max",
                                 transport=httpx.MockTransport(handler))
    assert r["status"] == "judge_error" and calls["n"] == 2
