-- SQLite schema. Mirrors app/models.py. Payload is stored as JSON text.
PRAGMA foreign_keys = ON;

CREATE TABLE users (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  role TEXT NOT NULL,
  department TEXT NOT NULL DEFAULT 'digital_engineering'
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
  parent_question_id TEXT REFERENCES questions(id),
  options_json TEXT NOT NULL DEFAULT '[]',   -- what the person could pick instead of typing
  allow_free_text INTEGER NOT NULL DEFAULT 1,
  entry_id TEXT                             -- the line of the person's own log, if any
);

CREATE TABLE answers (
  id TEXT PRIMARY KEY,
  checkin_id TEXT NOT NULL REFERENCES checkins(id),
  question_id TEXT NOT NULL REFERENCES questions(id),
  text TEXT NOT NULL,            -- stored AFTER secret redaction
  option_key TEXT,               -- the option picked, null when they typed an answer
  redacted INTEGER NOT NULL DEFAULT 0,
  substance_score INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE items (
  id TEXT PRIMARY KEY,
  department TEXT NOT NULL DEFAULT 'digital_engineering',
  owner_id TEXT NOT NULL REFERENCES users(id),
  item_type TEXT NOT NULL CHECK (item_type IN ('access','resource','person','procedure')),
  topic_key TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft'
    CHECK (status IN ('draft','confirmed','rejected','stale','superseded')),
  visibility TEXT NOT NULL DEFAULT 'private'
    CHECK (visibility IN ('private','team','successor')),
  source_answer_id TEXT NOT NULL REFERENCES answers(id),
  source_quote TEXT NOT NULL,
  unsupported_at_draft INTEGER NOT NULL DEFAULT 0,  -- model went beyond the answer
  created_at TEXT NOT NULL,
  last_confirmed TEXT,
  review_after_days INTEGER NOT NULL DEFAULT 90,
  replaces TEXT REFERENCES items(id),      -- set once the person says "this is how it works now"
  exception_to TEXT REFERENCES items(id)   -- a one-off; the item it points at stays as it is
);
CREATE INDEX idx_items_topic ON items(topic_key, status);

CREATE TABLE review_events (
  id TEXT PRIMARY KEY,
  item_id TEXT NOT NULL REFERENCES items(id),
  action TEXT NOT NULL CHECK (action IN ('approve','edit','reject')),
  changed_fields TEXT NOT NULL DEFAULT '[]',
  seconds_on_item REAL,
  was_flagged INTEGER NOT NULL DEFAULT 0,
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
