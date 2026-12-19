CREATE TABLE IF NOT EXISTS spans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trace_id TEXT NOT NULL,
  span_id TEXT NOT NULL UNIQUE,
  parent_span_id TEXT,
  name TEXT NOT NULL,
  gen_ai_system TEXT,
  gen_ai_request_model TEXT,
  gen_ai_input_tokens INTEGER,
  gen_ai_output_tokens INTEGER,
  agent_name TEXT,
  status TEXT NOT NULL,
  start_ts TEXT NOT NULL,
  end_ts TEXT,
  attrs_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_spans_trace ON spans(trace_id);
CREATE TABLE IF NOT EXISTS model_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  source_ref TEXT,
  agent TEXT,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  prompt_tokens INTEGER,
  completion_tokens INTEGER,
  cost_estimate REAL,
  cost_currency TEXT NOT NULL DEFAULT 'CNY',
  called_at TEXT,
  harvested_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_calls_dedup ON model_calls(source, source_ref);
CREATE TABLE IF NOT EXISTS eval_scores (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL REFERENCES eval_runs(id),
  criterion TEXT NOT NULL,
  score INTEGER NOT NULL,
  scored_by TEXT NOT NULL,
  judge_model TEXT,
  note TEXT,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_scores_uniq ON eval_scores(run_id, criterion, scored_by);
