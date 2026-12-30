import sqlite3
import pytest
from app.db import connect, init_schema

def test_all_five_tables_exist():
    conn = connect(":memory:")
    init_schema(conn)
    names = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"platform_orders", "processor_charges", "reconciliation_runs",
            "matches", "exceptions"} <= names

def test_unique_index_on_source_order_id():
    conn = connect(":memory:")
    init_schema(conn)
    unique_indexes = [r["name"] for r in conn.execute("PRAGMA index_list('platform_orders')")
                      if r["unique"]]
    assert any("source_order_id" in [row["name"] for row in
                                     conn.execute(f"PRAGMA index_info({idx})")]
               for idx in unique_indexes)

def test_duplicate_source_order_id_rejected():
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute(
        "INSERT INTO platform_orders (source_order_id, customer_email, amount_cents,"
        " currency, order_ts_local, tz_offset_minutes, order_ts_utc, status)"
        " VALUES ('ORD-1','a@b.co',1999,'USD','2026-01-01 10:00:00',330,"
        " '2026-01-01 04:30:00','paid')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO platform_orders (source_order_id, customer_email, amount_cents,"
            " currency, order_ts_local, tz_offset_minutes, order_ts_utc, status)"
            " VALUES ('ORD-1','c@d.co',2999,'EUR','2026-01-02 10:00:00',0,"
            " '2026-01-02 10:00:00','paid')")

def test_bad_charge_status_rejected():
    conn = connect(":memory:")
    init_schema(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO processor_charges (source_charge_id, customer_email, amount_cents,"
            " currency, fee_cents, converted_amount_cents, converted_currency, status, charge_ts_utc)"
            " VALUES ('CH-1','a@b.co',1999,'USD',88,191100,'USD','weird','2026-01-01 05:00:00')")

def test_match_requires_existing_run():
    conn = connect(":memory:")
    init_schema(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO matches (run_id, order_id, charge_id, email_score,"
            " time_score, amount_score, score) VALUES (999, 1, 1, 1.0, 1.0, 1.0, 1.0)")

def test_bad_reason_code_rejected():
    # Day-5: reason_code is a closed vocabulary — the schema enforces it too
    conn = connect(":memory:")
    init_schema(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO exceptions (run_id, side, order_id, reason_code, detail)"
            " VALUES (1, 'order', NULL, 'MADE_UP_CODE', 'x')")
