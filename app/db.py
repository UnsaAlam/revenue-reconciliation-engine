"""SQLite helpers. Raw tables are immutable (insert-only); result tables are append-only per run."""
import sqlite3

DDL = """
CREATE TABLE IF NOT EXISTS platform_orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_order_id TEXT NOT NULL UNIQUE,
  customer_email TEXT NOT NULL,
  amount_cents INTEGER NOT NULL,
  currency TEXT NOT NULL,
  order_ts_local TEXT NOT NULL,
  tz_offset_minutes INTEGER NOT NULL,
  order_ts_utc TEXT NOT NULL,
  status TEXT NOT NULL,
  ingested_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS processor_charges (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_charge_id TEXT NOT NULL UNIQUE,
  customer_email TEXT NOT NULL,
  amount_cents INTEGER NOT NULL,
  currency TEXT NOT NULL,
  fee_cents INTEGER NOT NULL,
  converted_amount_cents INTEGER NOT NULL,
  converted_currency TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('succeeded','refunded','failed')),
  charge_ts_utc TEXT NOT NULL,
  ingested_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS reconciliation_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT NOT NULL DEFAULT (datetime('now')),
  params_json TEXT NOT NULL,
  total_orders INTEGER, total_charges INTEGER,
  matched_count INTEGER, exceptions_count INTEGER,
  total_net_revenue_usd_cents INTEGER
);
CREATE TABLE IF NOT EXISTS matches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL REFERENCES reconciliation_runs(id),
  order_id INTEGER NOT NULL REFERENCES platform_orders(id),
  charge_id INTEGER NOT NULL REFERENCES processor_charges(id),
  email_score REAL NOT NULL, time_score REAL NOT NULL,
  amount_score REAL NOT NULL, score REAL NOT NULL,
  matched_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (order_id, charge_id, run_id)
);
CREATE TABLE IF NOT EXISTS exceptions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL REFERENCES reconciliation_runs(id),
  side TEXT NOT NULL CHECK (side IN ('order','charge')),
  order_id INTEGER REFERENCES platform_orders(id),
  charge_id INTEGER REFERENCES processor_charges(id),
  reason_code TEXT NOT NULL CHECK (reason_code IN
    ('LOW_CONFIDENCE','AMBIGUOUS_TIE','NO_MATCHING_CHARGE',
     'REFUNDED_OR_FAILED_CHARGE','CURRENCY_MISMATCH','UNMATCHED_CHARGE')),
  detail TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_matches_run_order  ON matches(run_id, order_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_matches_run_charge ON matches(run_id, charge_id);
"""

def connect(db_path: str) -> sqlite3.Connection:
    # check_same_thread=False: TestClient (and some servers) call handlers on a
    # different thread than the one that opened the connection; our access is
    # strictly one request at a time on a single shared connection.
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn

def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)