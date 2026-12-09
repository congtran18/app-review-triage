-- Migration 0001: initial schema.
-- Apply with the Wrangler migrations flow (see README). Never edit a migration that has already run;
-- add 0002_*.sql instead.

CREATE TABLE IF NOT EXISTS reviews (
  app_id      TEXT NOT NULL,
  country     TEXT NOT NULL,
  id          TEXT NOT NULL,
  rating      INTEGER NOT NULL,
  version     TEXT,
  title       TEXT,
  content     TEXT,
  author      TEXT,
  updated_at  TEXT,
  votes       INTEGER DEFAULT 0,
  category    TEXT,      -- NULL until classified; 'unclassified' if the model output was rejected
  severity    INTEGER,
  reason      TEXT,
  PRIMARY KEY (app_id, country, id)
);

CREATE INDEX IF NOT EXISTS idx_reviews_app ON reviews (app_id, country, updated_at);

CREATE TABLE IF NOT EXISTS digests (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  app_id      TEXT NOT NULL,
  country     TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  payload     TEXT NOT NULL,   -- JSON: themes (verified), dropped (with reasons), reviewCount
  kept        INTEGER NOT NULL,
  dropped     INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_digests_app ON digests (app_id, country, id);

-- One row per run. Written as 'running' first, then 'ok' or 'error'. A row still 'running' after its time means
-- the platform killed the run (CPU limit), which the try/except path cannot see.
CREATE TABLE IF NOT EXISTS runs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  app_id      TEXT NOT NULL,
  country     TEXT NOT NULL,
  started_at  TEXT NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('running', 'ok', 'error')),
  summary     TEXT NOT NULL   -- JSON: counts and the digest outcome, or the error type name
);

CREATE INDEX IF NOT EXISTS idx_runs_app ON runs (app_id, country, id);
