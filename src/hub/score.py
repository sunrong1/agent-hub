"""判分链路：对已完成的 eval_runs 做 LLM-as-judge 打分，落 eval_scores。

模型链：HUB_JUDGE_CHAIN=minimax:MiniMax-M4,qwen:qwen3.8-max
夜间(22:00-08:00)：HUB_JUDGE_CHAIN_NIGHT=qwen:qwen3.8-max,minimax:MiniMax-M4（阿里云 4 折）
  按顺序尝试，第一个成功就用；失败(额度耗尽/无 key/解析失败)自动降级到下一个，
  并在 eval_scores.note 标注 judge_degraded / judge_error —— 不静默。
幂等：eval_scores UNIQUE(run_id, criterion, scored_by)，重复判分用 INSERT OR REPLACE。
只判 status=ok 的 run（timeout/error 不判，指标口径与失败原因对齐）。
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone

from hub import judge

log = logging.getLogger("hub.score")

# 供应商名 -> (base_url 环境变量, api_key 环境变量, 默认模型)
PROVIDERS = {
    "minimax": ("MINIMAX_BASE_URL", "MINIMAX_API_KEY", "MiniMax-M4"),
    "qwen": ("QWEN_BASE_URL", "QWEN_API_KEY", "qwen3.8-max"),
}


def _night_window(now=None) -> bool:
    """阿里云 Token Plan 夜间折扣窗口：22:00 - 次日 08:00（Asia/Shanghai）。"""
    now = now or datetime.now(timezone(timedelta(hours=8)))
    return now.hour >= 22 or now.hour < 8


def chain() -> list[dict]:
    """解析 HUB_JUDGE_CHAIN -> [{provider, model, base_url, api_key}]

    夜间（22:00-08:00）用 HUB_JUDGE_CHAIN_NIGHT 覆盖：此时阿里云 qwen3.8-max
    Credits 享 4 折，折后 输入 4.8 / 输出 14.4 元/M，比 MiniMax-M4(5/20) 更便宜，
    且是旗舰判分模型 —— 夜间判分自动吃折扣，不必挪 cron。
    """
    raw = (os.environ.get("HUB_JUDGE_CHAIN") or "minimax:MiniMax-M4,qwen:qwen3.8-max").strip()
    night_raw = (os.environ.get("HUB_JUDGE_CHAIN_NIGHT") or "").strip()
    if night_raw and _night_window():
        raw = night_raw
    out = []
    for item in [x.strip() for x in raw.split(",") if x.strip()]:
        if ":" in item:
            prov, model = item.split(":", 1)
        else:
            prov, model = item, ""
        prov = prov.strip()
        if prov not in PROVIDERS:
            log.warning("unknown judge provider skipped: %s", prov)
            continue
        base_env, key_env, default_model = PROVIDERS[prov]
        out.append({
            "provider": prov,
            "model": (model or default_model).strip(),
            "base_url": (os.environ.get(base_env) or "").strip().rstrip("/"),
            "api_key": (os.environ.get(key_env) or "").strip(),
        })
    return out


def pending_runs(conn, limit: int = 50) -> list[int]:
    rows = conn.execute(
        "SELECT r.id FROM eval_runs r "
        "WHERE r.status='ok' AND NOT EXISTS ("
        "  SELECT 1 FROM eval_scores s WHERE s.run_id=r.id AND s.scored_by='judge' "
        "  AND COALESCE(s.note,'') NOT LIKE 'judge_error%') "
        "ORDER BY r.id LIMIT ?", (limit,)).fetchall()
    return [r[0] for r in rows]


def _criteria(expect: dict) -> list[str]:
    """判据 = expect_json 的键（success/relevance/format/tool_quality/must_fail...）"""
    keys = [k for k in (expect or {}).keys() if k != "must_fail"]
    return keys or ["success"]


async def score_run(conn, run_id: int, *, chain_override=None, timeout_s: int = 60) -> dict:
    row = conn.execute(
        "SELECT r.id, r.answer, r.agent, r.model, c.prompt, c.expect_json, c.title "
        "FROM eval_runs r JOIN eval_cases c ON c.id=r.case_id WHERE r.id=?", (run_id,)).fetchone()
    if not row:
        return {"run_id": run_id, "status": "not_found"}
    expect = {}
    if row["expect_json"]:
        try:
            expect = json.loads(row["expect_json"])
        except Exception:
            expect = {}
    criteria = _criteria(expect)
    expect_text = json.dumps(expect, ensure_ascii=False)

    ch = chain_override if chain_override is not None else chain()
    if not ch:
        return {"run_id": run_id, "status": "no_chain"}

    last = None
    degraded = []
    for i, p in enumerate(ch):
        if not p["api_key"] or not p["base_url"]:
            degraded.append(f"{p['provider']}:missing_credentials")
            continue
        try:
            res = await judge.judge_answer(
                row["prompt"], expect_text, (row["answer"] or "")[:6000],
                api_key=p["api_key"], base_url=p["base_url"], model=p["model"],
                timeout_s=timeout_s)
        except Exception as e:
            degraded.append(f"{p['provider']}:exception:{type(e).__name__}")
            last = {"status": "judge_error"}
            continue
        if res.get("status") != "ok" or not res.get("scores"):
            degraded.append(f"{p['provider']}:{res.get('status')}")
            last = res
            continue

        note = "judge_degraded:" + ",".join(degraded) if degraded else None
        n = 0
        for s in res["scores"]:
            crit = s.get("criterion")
            if crit not in criteria:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO eval_scores"
                "(run_id,criterion,scored_by,score,judge_model,note) VALUES(?,?,?,?,?,?)",
                (run_id, crit, "judge", 1 if s.get("score") else 0, p["model"],
                 (s.get("reason") or "")[:40] if not note else note))
            n += 1
        conn.commit()
        return {"run_id": run_id, "status": "ok", "judge": p["model"],
                "criteria": criteria, "scored": n, "degraded": degraded}

    # 全部失败：落一条可查的痕迹，不静默
    conn.execute(
        "INSERT OR REPLACE INTO eval_scores"
        "(run_id,criterion,scored_by,score,judge_model,note) VALUES(?,?,?,?,?,?)",
        (run_id, criteria[0], "judge", 0, None,
         "judge_error:" + ",".join(degraded)[:180]))
    conn.commit()
    return {"run_id": run_id, "status": "judge_error", "degraded": degraded,
            "last": (last or {}).get("status")}


async def score_pending(conn, *, limit: int = 50) -> dict:
    ids = pending_runs(conn, limit=limit)
    ok = err = 0
    for rid in ids:
        r = await score_run(conn, rid)
        if r.get("status") == "ok":
            ok += 1
        else:
            err += 1
    return {"pending": len(ids), "ok": ok, "error": err}
