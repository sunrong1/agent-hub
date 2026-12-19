import json
import uuid
from typing import Mapping

from opentelemetry.trace import StatusCode

from hub import trace, verifier


async def run_case(conn, case_id: int, adapters: Mapping, *, model=None,
                   prompt_version: str = "v1", batch_id: str = None):
    batch_id = batch_id or str(uuid.uuid4())
    case = conn.execute("SELECT prompt, expect_json FROM eval_cases WHERE id=?",
                        (case_id,)).fetchone()
    # p3：任务可在 expect_json 声明 declares_write_tools——声明了写工具就必须有
    # verifier 判定记录，否则 fail-open（验证网有洞却静默通过）。
    try:
        expect = json.loads(case["expect_json"] or "{}")
    except (ValueError, TypeError):
        expect = {}
    declared_write_tools = expect.get("declares_write_tools") or []
    has_verifier_judgment = False
    runs = []
    tracer = trace.init_tracer(conn)
    for name, adapter in adapters.items():
        with tracer.start_as_current_span("eval.run", attributes={
                "hub.agent": name,
                # 标准维度：Phoenix 靠 operation.name 认出 AGENT kind，agent.name 承载 agent 维度
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.name": name,
                "gen_ai.request.model": model or "default"}) as span:
            r = await adapter.run(case["prompt"], model=model, timeout_s=180)
            # p2：trace_id 从当前 span 取，写进 eval_runs 作为台账→span 归因关联键。
            # 失败 run 靠它 join 回 span(hub.status/status) 定位 timeout/crash。
            trace_id_hex = format(span.get_span_context().trace_id, "032x")
            if r.prompt_tokens is not None:
                span.set_attribute("gen_ai.usage.input_tokens", r.prompt_tokens)
            if r.completion_tokens is not None:
                span.set_attribute("gen_ai.usage.output_tokens", r.completion_tokens)
            span.set_attribute("hub.status", r.status)
            if r.status != "ok":
                span.set_status(StatusCode.ERROR)
        model_used = r.model or model or "default"
        conn.execute(
            "INSERT OR IGNORE INTO eval_runs "
            "(case_id,batch_id,agent,model,prompt_version,answer,latency_ms,"
            "prompt_tokens,completion_tokens,status,trace_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (case_id, batch_id, name, model_used, prompt_version, r.answer,
             r.latency_ms, r.prompt_tokens, r.completion_tokens, r.status,
             trace_id_hex))
        runs.append({"agent": name, "model": model_used, "status": r.status})
        # p1：带 expect_json 判定字段的题，对每个 agent 的回答做确定性判定，
        # 结果落 verifier_checks(target='eval')——评测判定第一次有了确定性数据源。
        v = verifier.verify_eval_answer(r.answer, case["expect_json"])
        if v["result"] != "skip":
            has_verifier_judgment = True
            conn.execute(
                "INSERT INTO verifier_checks(target,ref,layer,result,hits_json,agent_id) "
                "VALUES('eval',?,?,?,?,?)",
                ("%s/%s" % (batch_id, case_id), "rule", v["result"],
                 json.dumps(v["hits"], ensure_ascii=False), name))
        # 立即提交：否则下一次 agent 的长时 run 期间本连接持有 WAL 写锁，
        # 把同库其它写者（vault_write / blog_write）全部堵成 "database is locked"。
        conn.commit()
    # p3：声明写工具却无 verifier 判定 → batch 标 not-ok + 落 error span。
    # 只写 verifier_checks(target='eval_batch') 与 span，不改 eval_runs.status——
    # 保住现有 eval_ok/eval_runs(14/15) 口径不回退。
    if declared_write_tools and not has_verifier_judgment:
        hits = [{"case_id": case_id, "write_tools": declared_write_tools}]
        conn.execute(
            "INSERT INTO verifier_checks(target,ref,layer,result,hits_json) "
            "VALUES('eval_batch',?,'fail_open','fail',?)",
            (batch_id, json.dumps(hits, ensure_ascii=False)))
        with tracer.start_as_current_span("eval.batch.fail_open", attributes={
                "hub.batch_id": batch_id,
                "hub.case_id": case_id,
                "hub.write_tools": ",".join(declared_write_tools),
                "hub.reason": "declared_write_tools_without_verifier_judgment"}) as fo_span:
            fo_span.set_status(StatusCode.ERROR)
    conn.commit()
    return runs


def batch_health(conn, batch_id):
    """只读：batch 是否 not-ok + fail-open 原因列表（不依赖 eval_runs.status）。"""
    out = {"batch_id": batch_id, "ok": True, "fail_open": []}
    for r in conn.execute(
            "SELECT hits_json FROM verifier_checks WHERE target='eval_batch' "
            "AND ref=? AND layer='fail_open' AND result='fail'", (batch_id,)):
        out["ok"] = False
        try:
            out["fail_open"].extend(json.loads(r["hits_json"] or "[]"))
        except (ValueError, TypeError):
            pass
    return out


def _classify(status):
    """失败分类口径：timeout(超时) / crash(非零退出/异常) / gate(门禁拦截)。"""
    if status in ("timeout", "timed_out"):
        return "timeout"
    if status in ("gate", "blocked", "rejected"):
        return "gate"
    return "crash"


def failed_run_attribution(conn):
    """只读归因：给出每条非 ok run 的 run_id + 失败分类 + 关联 span 状态。

    p2 验收口径——能给出 run_id + 失败分类。台账带 trace_id 后 join spans：
    span_status=error 表示 span 层确实标了错；span_status=None 表示没有关联 span
    （历史未回填的 run），不静默吞掉,如实标注 NO_SPAN。
    """
    rows = conn.execute(
        "SELECT r.id AS run_id, r.batch_id, r.agent, r.model, r.status, r.trace_id, "
        "r.created_at, s.status AS span_status, s.attrs_json AS span_attrs "
        "FROM eval_runs r LEFT JOIN spans s ON r.trace_id = s.trace_id "
        "WHERE r.status != 'ok' ORDER BY r.created_at").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["class"] = _classify(d["status"])
        if d["span_status"]:
            d["attribution"] = "linked"
        else:
            d["attribution"] = "NO_SPAN"
        d.pop("span_attrs", None)  # 原始 attrs 不进只读输出,避免噪声
        out.append(d)
    return out


def backfill_eval_trace_ids(conn):
    """历史失败 run 回填 trace_id：按 agent+model+status+时间 匹配 eval.run error span。

    匹配窗口：span.start_ts ≈ run.created_at − latency_ms（±8s）。
    匹配不上不强行关联（返回计数只算成功回填的）——宁可留 NO_SPAN 也不制造假归因。
    只处理 trace_id IS NULL 的 run，幂等可重跑。
    """
    import json as _json
    from datetime import datetime, timedelta, timezone

    def _parse(ts):
        if not ts:
            return None
        try:
            return datetime.strptime(ts[:23], "%Y-%m-%dT%H:%M:%S.%f").replace(
                tzinfo=timezone.utc)
        except ValueError:
            return None

    spans = conn.execute(
        "SELECT trace_id,agent_name,gen_ai_request_model,status,start_ts,attrs_json "
        "FROM spans WHERE name='eval.run' AND status='error'").fetchall()
    pool = []
    for s in spans:
        sd = dict(s)
        attrs = _json.loads(sd["attrs_json"] or "{}")
        pool.append({"trace_id": sd["trace_id"], "agent": sd["agent_name"],
                     "model": sd["gen_ai_request_model"],
                     "hub_status": attrs.get("hub.status"),
                     "start": _parse(sd["start_ts"])})

    runs = conn.execute(
        "SELECT id,agent,model,status,latency_ms,created_at FROM eval_runs "
        "WHERE trace_id IS NULL AND status != 'ok'").fetchall()
    n = 0
    used = set()
    for r in runs:
        rd = dict(r)
        created = _parse(rd["created_at"])
        if not created:
            continue
        approx = created - timedelta(milliseconds=rd["latency_ms"] or 0)
        best = None
        best_delta = None
        for i, s in enumerate(pool):
            if i in used or s["start"] is None:
                continue
            if s["agent"] != rd["agent"] or s["model"] != rd["model"]:
                continue
            if s["hub_status"] != rd["status"]:
                continue
            delta = abs((s["start"] - approx).total_seconds())
            if delta <= 8 and (best_delta is None or delta < best_delta):
                best, best_delta = i, delta
        if best is not None:
            conn.execute("UPDATE eval_runs SET trace_id=? WHERE id=?",
                         (pool[best]["trace_id"], rd["id"]))
            used.add(best)
            n += 1
    conn.commit()
    return n
