from hub import trace

def test_span_lands_in_sqlite(conn):
    tracer = trace.init_tracer(conn)
    with tracer.start_as_current_span("eval.run", attributes={
            "gen_ai.system": "minimax", "gen_ai.request.model": "m",
            "gen_ai.usage.input_tokens": 10, "gen_ai.usage.output_tokens": 3,
            "hub.agent": "hermes"}):
        pass
    row = conn.execute("SELECT name,gen_ai_system,gen_ai_input_tokens,gen_ai_output_tokens,agent_name,status FROM spans").fetchone()
    assert row["name"] == "eval.run"
    assert row["gen_ai_input_tokens"] == 10 and row["gen_ai_output_tokens"] == 3
    assert row["agent_name"] == "hermes" and row["status"] == "ok"



def _fake_otlp(monkeypatch, captured):
    import opentelemetry.exporter.otlp.proto.http.trace_exporter as mod
    from opentelemetry.sdk.trace.export import SpanExportResult

    class FakeExporter:
        def __init__(self, endpoint=None, headers=None):
            captured["endpoint"] = endpoint
            captured["headers"] = headers

        def export(self, spans):
            return SpanExportResult.SUCCESS

        def shutdown(self):
            pass

        def force_flush(self, timeout_millis=30000):
            return True

    monkeypatch.setattr(mod, "OTLPSpanExporter", FakeExporter)


def test_otlp_project_header_set(monkeypatch, conn):
    captured = {}
    _fake_otlp(monkeypatch, captured)
    monkeypatch.setenv("HUB_OTLP_ENDPOINT", "http://127.0.0.1:6006/v1/traces")
    monkeypatch.setenv("HUB_OTLP_TOKEN", "tok")
    monkeypatch.setenv("HUB_OTLP_PROJECT", "hub")
    trace.init_tracer(conn)
    assert captured["headers"]["Authorization"] == "Bearer tok"
    assert captured["headers"]["x-project-name"] == "hub"


def test_otlp_no_project_header_when_unset(monkeypatch, conn):
    captured = {}
    _fake_otlp(monkeypatch, captured)
    monkeypatch.setenv("HUB_OTLP_ENDPOINT", "http://127.0.0.1:6006/v1/traces")
    monkeypatch.setenv("HUB_OTLP_TOKEN", "tok")
    monkeypatch.delenv("HUB_OTLP_PROJECT", raising=False)
    trace.init_tracer(conn)
    assert "x-project-name" not in (captured["headers"] or {})
