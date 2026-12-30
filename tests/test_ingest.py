"""Ingestion: CSV -> raw tables. Idempotent, normalized, transactional on bad rows."""
import csv

import pytest

from app import ingest
from app.datagen import generate
from app.normalize import parse_utc, to_utc

ORDERS_CSV = """source_order_id,customer_email,amount,currency,order_ts_local,tz_offset_minutes,status
ORD-001,Alice@Example.COM ,19.99,USD,2026-01-01 10:00:00,330,paid
ORD-002,bob@example.com,49.00,EUR,2026-01-02 12:00:00,0,paid
"""

CHARGES_CSV = """source_charge_id,customer_email,amount,currency,fee_cents,converted_amount_cents,converted_currency,status,charge_ts_utc
CHG-001,alice@example.com,19.99,USD,88,1911,USD,succeeded,2026-01-01 06:00:00
CHG-002,bob@example.com,49.00,EUR,145,5292,USD,refunded,2026-01-02 15:00:00
"""


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return p


def test_parse_utc_naive_is_utc():
    assert parse_utc("2026-01-01 06:00:00").tzinfo is not None
    assert parse_utc("2026-01-01 06:00:00") == to_utc("2026-01-01 06:00:00", 0)


def test_ingest_orders_normalizes_and_converts(conn, tmp_path):
    n = ingest.ingest_orders(conn, _write(tmp_path, "orders.csv", ORDERS_CSV))
    assert n == 2
    row = conn.execute(
        "SELECT * FROM platform_orders WHERE source_order_id='ORD-001'"
    ).fetchone()
    assert row["customer_email"] == "alice@example.com"  # trimmed + lowercased
    assert row["amount_cents"] == 1999
    assert row["order_ts_utc"] == to_utc("2026-01-01 10:00:00", 330).isoformat()
    assert parse_utc(row["order_ts_utc"]) == to_utc("2026-01-01 10:00:00", 330)


def test_reingest_is_idempotent(conn, tmp_path):
    p = _write(tmp_path, "orders.csv", ORDERS_CSV)
    assert ingest.ingest_orders(conn, p) == 2
    assert ingest.ingest_orders(conn, p) == 0


def test_duplicate_source_id_within_csv_keeps_first(conn, tmp_path):
    p = _write(tmp_path, "dup.csv", ORDERS_CSV +
               "ORD-001,other@example.com,99.00,USD,2026-01-03 10:00:00,0,paid\n")
    assert ingest.ingest_orders(conn, p) == 2  # third row ignored
    kept = conn.execute(
        "SELECT amount_cents FROM platform_orders WHERE source_order_id='ORD-001'"
    ).fetchone()
    assert kept["amount_cents"] == 1999


def test_malformed_row_rolls_back_and_names_row(conn, tmp_path):
    p = _write(tmp_path, "bad.csv", ORDERS_CSV +
               "ORD-003,carol@example.com,not-a-number,USD,2026-01-03 10:00:00,0,paid\n")
    with pytest.raises(ValueError, match="row 3"):
        ingest.ingest_orders(conn, p)
    # transactional: the two valid rows above the bad one did not persist
    n = conn.execute("SELECT COUNT(*) c FROM platform_orders").fetchone()["c"]
    assert n == 0


def test_unsupported_order_currency_fails_loud(conn, tmp_path):
    # a currency outside FX_TO_USD would KeyError build_outputs mid-run (half-
    # written run row); the ingest boundary is where it must fail
    p = _write(tmp_path, "cad.csv", ORDERS_CSV.replace("USD", "CAD", 1))
    with pytest.raises(ValueError, match=r"row 1.*CAD"):
        ingest.ingest_orders(conn, p)
    assert conn.execute(
        "SELECT COUNT(*) c FROM platform_orders").fetchone()["c"] == 0


def test_unsupported_charge_currency_fails_loud(conn, tmp_path):
    p = _write(tmp_path, "cad.csv", CHARGES_CSV.replace("USD", "CAD", 1))
    with pytest.raises(ValueError, match=r"row 1.*CAD"):
        ingest.ingest_charges(conn, p)
    assert conn.execute(
        "SELECT COUNT(*) c FROM processor_charges").fetchone()["c"] == 0


def test_unknown_status_fails_loud_not_silently(conn, tmp_path):
    # OR IGNORE would swallow the CHECK violation and drop the row; it must fail
    bad = CHARGES_CSV.replace("succeeded", "settled")
    p = _write(tmp_path, "settled.csv", bad)
    with pytest.raises(ValueError, match="row 1"):
        ingest.ingest_charges(conn, p)
    assert conn.execute(
        "SELECT COUNT(*) c FROM processor_charges").fetchone()["c"] == 0


def test_truncated_row_rolls_back_and_names_row(conn, tmp_path):
    p = _write(tmp_path, "trunc.csv", ORDERS_CSV + "ORD-003,carol@example.com\n")
    with pytest.raises(ValueError, match="row 3"):
        ingest.ingest_orders(conn, p)
    assert conn.execute(
        "SELECT COUNT(*) c FROM platform_orders").fetchone()["c"] == 0


def test_csv_parse_error_names_the_failing_row(conn, tmp_path):
    # reader-level errors fire while reading row N, after N-1 rows succeeded —
    # the reported row must be the failing one, not the last good one
    import csv as csv_mod
    old_limit = csv_mod.field_size_limit(50)
    try:
        p = _write(tmp_path, "huge.csv", ORDERS_CSV +
                   "ORD-003," + "x" * 100 + "@e.com,1.00,USD,2026-01-03 10:00:00,0,paid\n")
        with pytest.raises(ValueError, match="row 3"):
            ingest.ingest_orders(conn, p)
    finally:
        csv_mod.field_size_limit(old_limit)


def test_missing_file_propagates_raw_not_as_row_zero(conn, tmp_path):
    # file-level errors are not row errors — no fake row number
    with pytest.raises(FileNotFoundError):
        ingest.ingest_orders(conn, tmp_path / "nope.csv")


def test_ingest_charges_stores_int_fields(conn, tmp_path):
    p = _write(tmp_path, "charges.csv", CHARGES_CSV)
    assert ingest.ingest_charges(conn, p) == 2
    row = conn.execute(
        "SELECT * FROM processor_charges WHERE source_charge_id='CHG-001'"
    ).fetchone()
    assert row["amount_cents"] == 1999
    assert row["fee_cents"] == 88
    assert row["converted_amount_cents"] == 1911
    assert row["status"] == "succeeded"
    assert ingest.ingest_charges(conn, p) == 0


def test_datagen_csvs_ingest_cleanly(conn, tmp_path):
    orders_p, charges_p = generate(tmp_path / "data", seed=42)
    with open(orders_p) as f:
        n_orders = len(list(csv.DictReader(f)))
    with open(charges_p) as f:
        n_charges = len(list(csv.DictReader(f)))
    assert ingest.ingest_orders(conn, orders_p) == n_orders
    assert ingest.ingest_charges(conn, charges_p) == n_charges