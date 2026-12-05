-- SQLite schema. Mirrors app/models.py. Payload is stored as JSON text.
PRAGMA foreign_keys = ON;

CREATE TABLE users (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  role TEXT NOT NULL,
  department TEXT NOT NULL DEFAULT 'mining_ops'
);

CREATE TABLE checkins (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES users(id),
  week_index INTEGER NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  n_questions INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE questions (
  id TEXT PRIMARY KEY,
  checkin_id TEXT NOT NULL REFERENCES checkins(id),
  qtype TEXT NOT NULL,
  text TEXT NOT NULL,
  target_topic_key TEXT,
  gap_reason TEXT,
  is_followup INTEGER NOT NULL DEFAULT 0,
  parent_question_id TEXT REFERENCES questions(id)
);

CREATE TABLE answers (
  id TEXT PRIMARY KEY,
  checkin_id TEXT NOT NULL REFERENCES checkins(id),
  question_id TEXT NOT NULL REFERENCES questions(id),
  text TEXT NOT NULL,            -- stored AFTER secret redaction
  redacted INTEGER NOT NULL DEFAULT 0,
  substance_score INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE items (
  id TEXT PRIMARY KEY,
  department TEXT NOT NULL DEFAULT 'mining_ops',
  owner_id TEXT NOT NULL REFERENCES users(id),
  item_type TEXT NOT NULL CHECK (item_type IN ('access','resource','person')),
  topic_key TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft'
    CHECK (status IN ('draft','confirmed','rejected','stale')),
  visibility TEXT NOT NULL DEFAULT 'private'
    CHECK (visibility IN ('private','team','successor')),
  source_answer_id TEXT NOT NULL REFERENCES answers(id),
  source_quote TEXT NOT NULL,
  is_planted_wrong INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  last_confirmed TEXT,
  review_after_days INTEGER NOT NULL DEFAULT 90
);
CREATE INDEX idx_items_topic ON items(topic_key, status);

CREATE TABLE review_events (
  id TEXT PRIMARY KEY,
  item_id TEXT NOT NULL REFERENCES items(id),
  action TEXT NOT NULL CHECK (action IN ('approve','edit','reject')),
  changed_fields TEXT NOT NULL DEFAULT '[]',
  seconds_on_item REAL,
  was_planted_wrong INTEGER NOT NULL DEFAULT 0,
  at TEXT NOT NULL
);

-- Append-only: no UPDATE or DELETE is issued by app code.
CREATE TABLE audit_log (
  id TEXT PRIMARY KEY,
  at TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  action TEXT NOT NULL,
  target_type TEXT NOT NULL,
  target_id TEXT NOT NULL,
  detail TEXT
);
