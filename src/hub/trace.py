"""OTel GenAI 语义 trace，自定义 SQLite exporter，不上 collector。
属性名以 opentelemetry-sdk 1.27 的 GenAI 语义约定为准。"""
import json
import os
from datetime import datetime, timezone

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (BatchSpanProcessor, SimpleSpanProcessor,
                                           SpanExporter, SpanExportResult)
from opentelemetry.trace import StatusCode


def _ts(ns):
    if not ns:
        return None
    return datetime.fromtimestamp(ns / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class SQLiteExporter(SpanExporter):
    def __init__(self, conn):
        self.conn = conn

    def export(self, spans):
        for s in spans:
            attrs = dict(s.attributes or {})
            status = "error" if s.status.status_code == StatusCode.ERROR else "ok"
            self.conn.execute(
                "INSERT OR IGNORE INTO spans(trace_id,span_id,parent_span_id,name,"
                "gen_ai_system,gen_ai_request_model,gen_ai_input_tokens,gen_ai_output_tokens,"
                "agent_name,status,start_ts,end_ts,attrs_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (format(s.context.trace_id, "032x"), format(s.context.span_id, "016x"),
                 format(s.parent.span_id, "016x") if s.parent else None, s.name,
                 attrs.get("gen_ai.system"), attrs.get("gen_ai.request.model"),
                 attrs.get("gen_ai.usage.input_tokens"), attrs.get("gen_ai.usage.output_tokens"),
                 attrs.get("hub.agent"), status, _ts(s.start_time), _ts(s.end_time),
                 json.dumps(attrs, ensure_ascii=False, default=str)))
        self.conn.commit()
        return SpanExportResult.SUCCESS

    def shutdown(self):
        pass


def init_tracer(conn):
    provider = TracerProvider()
    # 事实库：spans 表仍要留（hub.db 是 system of record）
    provider.add_span_processor(SimpleSpanProcessor(SQLiteExporter(conn)))
    # 分析层：可选 OTLP 导出到 Phoenix（HUB_OTLP_ENDPOINT 未设则不发）
    endpoint = (os.environ.get("HUB_OTLP_ENDPOINT") or "").strip()
    if endpoint:
        # 延迟导入：不配 endpoint 就不需要 exporter 依赖，hub 不会因为缺包起不来
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        # Phoenix 开启鉴权后 OTLP 写入也要凭据(HUB_OTLP_TOKEN=PHOENIX_ADMIN_SECRET)
        tok = (os.environ.get("HUB_OTLP_TOKEN") or "").strip()
        headers = {"Authorization": "Bearer " + tok} if tok else {}
        # 分流：hub 自发 span 进独立 Phoenix project，与 hermes-dev / hermes-claw 分开
        project = (os.environ.get("HUB_OTLP_PROJECT") or "").strip()
        if project:
            headers["x-project-name"] = project
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, headers=headers or None)))
    return provider.get_tracer("hub")


def record_harvest_span(conn, *, source_ref, agent, model, input_tokens,
                        output_tokens, source, called_at=None):
    """为收割的选手调用补一条 trace 元数据（P1-3：成本→决策链路可对账）。

    用 source_ref 派生确定性 trace_id/span_id + INSERT OR IGNORE 保证幂等：
    重复收割同一调用不产生重复 span。不经过 OTel API（那无法外部指定 trace_id）。
    """
    import hashlib
    digest = hashlib.md5(source_ref.encode()).digest()
    trace_id = int.from_bytes(digest[:16], "big") or 1
    span_id = int.from_bytes(digest[8:16], "big") or 1
    attrs = {
        "gen_ai.system": "harvest",
        "gen_ai.operation.name": "harvest",
        "gen_ai.agent.name": agent,
        "hub.agent": agent,
        "gen_ai.request.model": model,
        "gen_ai.usage.input_tokens": input_tokens or 0,
        "gen_ai.usage.output_tokens": output_tokens or 0,
        "hub.source": source,
        "hub.source_ref": source_ref,
        "hub.status": "ok",
    }
    conn.execute(
        "INSERT INTO spans(trace_id,span_id,parent_span_id,name,"
        "gen_ai_system,gen_ai_request_model,gen_ai_input_tokens,gen_ai_output_tokens,"
        "agent_name,status,start_ts,end_ts,attrs_json) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(span_id) DO UPDATE SET "
        "gen_ai_input_tokens=excluded.gen_ai_input_tokens, "
        "gen_ai_output_tokens=excluded.gen_ai_output_tokens, "
        "attrs_json=excluded.attrs_json, end_ts=excluded.end_ts "
        "WHERE spans.gen_ai_input_tokens IS NOT excluded.gen_ai_input_tokens "
        "OR spans.gen_ai_output_tokens IS NOT excluded.gen_ai_output_tokens",
        (format(trace_id, "032x"), format(span_id, "016x"), None, "hub.harvest",
         "harvest", model, input_tokens or 0, output_tokens or 0, agent, "ok",
         called_at, called_at, json.dumps(attrs, ensure_ascii=False)))
