from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  idempotency_key TEXT NOT NULL,
  account TEXT NOT NULL,
  contact TEXT NOT NULL,
  contact_norm TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('text','image')),
  payload TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('pending','running','verified','sent','failed','manual','cancelled')),
  dry_run INTEGER NOT NULL DEFAULT 0,
  attempts INTEGER NOT NULL DEFAULT 0,
  lease_until INTEGER,
  worker_id TEXT,
  last_step TEXT,
  fail_reason TEXT,
  send_attempted INTEGER NOT NULL DEFAULT 0,
  callback_url TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  UNIQUE(account, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state, created_at);
CREATE TABLE IF NOT EXISTS task_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT NOT NULL,
  step TEXT NOT NULL,
  level TEXT NOT NULL CHECK(level IN ('info','warn','error')),
  detail TEXT,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_task ON task_events(task_id, created_at);
CREATE TABLE IF NOT EXISTS callback_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT NOT NULL,
  url TEXT NOT NULL,
  payload TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('pending','delivering','delivered','dead')),
  attempts INTEGER NOT NULL DEFAULT 0,
  next_at INTEGER NOT NULL,
  last_error TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_callbacks_due ON callback_jobs(state, next_at);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA synchronous=NORMAL')
    conn.execute('PRAGMA busy_timeout=5000')
    return conn


def init_db(path: Path | str) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.execute('BEGIN IMMEDIATE')
        columns = {row['name'] for row in conn.execute('PRAGMA table_info(tasks)')}
        if 'wait_count' not in columns:
            for definition in ('wait_count INTEGER NOT NULL DEFAULT 0', 'next_attempt_at INTEGER',
                               'wait_deadline INTEGER', 'original_failure TEXT', 'failure_step TEXT'):
                conn.execute(f'ALTER TABLE tasks ADD COLUMN {definition}')
            conn.execute('''UPDATE tasks SET
                original_failure=(SELECT detail FROM task_events WHERE task_id=tasks.id
                                  AND step='MANUAL' ORDER BY id DESC LIMIT 1),
                failure_step=(SELECT step FROM task_events WHERE task_id=tasks.id
                              AND step IN ('LEASED','PREFLIGHT','SEARCHING','PICKING','VERIFIED','SENDING')
                              ORDER BY id DESC LIMIT 1)
                WHERE state='manual' OR last_step IN ('MANUAL_NOT_SENT','MANUAL_CANCELLED','MANUAL_RESOLVED_SENT')''')
        conn.execute('COMMIT')
    finally:
        conn.close()
