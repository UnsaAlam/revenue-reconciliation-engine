"""Hand-built-fixture helpers mirroring exactly what ingest produces:
normalized emails, aware order timestamps (to_utc(...).isoformat()),
charge timestamps stored as the naive strings datagen writes."""
from app.normalize import normalize_email, to_utc


def insert_order(conn, source_id, email, amount_cents, currency="USD",
                 ts_utc="2026-01-01 12:00:00", status="paid"):
    conn.execute(
        "INSERT INTO platform_orders (source_order_id, customer_email, amount_cents,"
        " currency, order_ts_local, tz_offset_minutes, order_ts_utc, status)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (source_id, normalize_email(email), amount_cents, currency, ts_utc, 0,
         to_utc(ts_utc, 0).isoformat(), status))
    return conn.execute("SELECT id FROM platform_orders WHERE source_order_id=?",
                        (source_id,)).fetchone()["id"]


def insert_charge(conn, source_id, email, amount_cents, currency="USD",
                  ts_utc="2026-01-01 13:00:00", status="succeeded"):
    conn.execute(
        "INSERT INTO processor_charges (source_charge_id, customer_email, amount_cents,"
        " currency, fee_cents, converted_amount_cents, converted_currency, status,"
        " charge_ts_utc) VALUES (?,?,?,?,?,?,?,?,?)",
        (source_id, normalize_email(email), amount_cents, currency, 0, amount_cents,
         "USD", status, ts_utc))
    return conn.execute("SELECT id FROM processor_charges WHERE source_charge_id=?",
                        (source_id,)).fetchone()["id"]


def insert_run(conn):
    return conn.execute(
        "INSERT INTO reconciliation_runs (params_json) VALUES ('{}')").lastrowid