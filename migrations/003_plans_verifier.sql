CREATE TABLE IF NOT EXISTS plans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  plan_date TEXT NOT NULL UNIQUE,
  draft_json TEXT NOT NULL,
  generated_by TEXT,
  status TEXT NOT NULL DEFAULT 'draft',
  approved_json TEXT,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  approved_at TEXT
);
CREATE TABLE IF NOT EXISTS verifier_checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  target TEXT NOT NULL,
  ref TEXT,
  layer TEXT NOT NULL DEFAULT 'rule',
  result TEXT NOT NULL,
  hits_json TEXT,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
