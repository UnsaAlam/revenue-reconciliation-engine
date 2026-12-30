import csv
from decimal import Decimal
import pytest
from app import config
from app.datagen import N_PLANTED_CHARGES, N_PLANTED_ORDERS, generate
from app.normalize import cents, normalize_email

@pytest.fixture
def csvs(tmp_path):
    return generate(tmp_path, seed=42)

def read(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))

def test_row_counts_within_bounds(csvs):
    # config bounds the random body; planted rows are a fixed add-on
    orders, charges = csvs
    n_orders = len(read(orders)) - N_PLANTED_ORDERS
    n_charges = len(read(charges)) - N_PLANTED_CHARGES
    assert config.N_ORDERS_MIN <= n_orders <= config.N_ORDERS_MAX
    assert config.N_CHARGES_MIN <= n_charges <= config.N_CHARGES_MAX

def test_at_least_three_currencies(csvs):
    orders, charges = csvs
    currencies = {r["currency"] for r in read(orders)}
    assert len(currencies) >= 3

def test_refunded_and_failed_charges_present(csvs):
    orders, charges = csvs
    statuses = [r["status"] for r in read(charges)]
    assert statuses.count("refunded") >= 1
    assert statuses.count("failed") >= 1

def test_charge_statuses_in_schema_vocabulary(csvs):
    # Day-2 ingest CHECKs status IN ('succeeded','refunded','failed')
    orders, charges = csvs
    statuses = [r["status"] for r in read(charges)]
    assert set(statuses) <= {"succeeded", "refunded", "failed"}
    assert statuses.count("succeeded") >= 1

def test_some_order_has_no_matching_charge(csvs):
    # ~10% of orders have no charge: their email must appear in no charge row
    orders, charges = csvs
    charge_emails = {normalize_email(r["customer_email"]) for r in read(charges)}
    order_emails = [normalize_email(r["customer_email"]) for r in read(orders)]
    lonely = [e for e in order_emails if e not in charge_emails]
    assert len(lonely) >= 1

def test_alt_emails_present(csvs):
    orders, charges = csvs
    order_emails = {normalize_email(r["customer_email"]) for r in read(orders)}
    charge_emails = [normalize_email(r["customer_email"]) for r in read(charges)]
    # some charge email is not any order email -> the alt-email case is planted
    assert any(c not in order_emails for c in charge_emails)

def test_deterministic_same_seed(tmp_path):
    a1, b1 = generate(tmp_path / "a", seed=42)
    a2, b2 = generate(tmp_path / "b", seed=42)
    assert a1.read_bytes() == a2.read_bytes()
    assert b1.read_bytes() == b2.read_bytes()
    a3, b3 = generate(tmp_path / "c", seed=7)
    assert a1.read_bytes() != a3.read_bytes()  # different seed -> different data

def test_amounts_are_integer_cents_parsable(csvs):
    # amount round-trips through cents(): exact 2-decimal money, no float drift;
    # the planted fractional row is the one deliberate exception (half-up to 8000)
    orders, charges = csvs
    for path in (orders, charges):
        for r in read(path):
            c = cents(r["amount"])
            if r["amount"] == "79.995":
                assert c == 8000
            else:
                assert Decimal(r["amount"]) == Decimal(c) / 100

def test_timestamps_and_offsets_present(csvs):
    orders, _ = csvs
    for r in read(orders):
        assert r["tz_offset_minutes"] != ""
        int(r["tz_offset_minutes"])  # parses

# --- planted edge-case rows (deterministic by construction, Day-5 enrichment) ---

def _ingest_all(conn, csvs):
    from app import ingest
    orders_csv, charges_csv = csvs
    ingest.ingest_orders(conn, orders_csv)
    ingest.ingest_charges(conn, charges_csv)
    return conn


def test_planted_tie_cluster(conn, tmp_path):
    # 2 orders + 3 charges, same email, all scores 1.0: one claims, one ties, 2 stray
    _ingest_all(conn, generate(tmp_path, seed=42))
    conn.execute("INSERT INTO reconciliation_runs (params_json) VALUES ('{}')")
    run_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    from app.matcher import run_match
    run_match(conn, run_id)
    rows = conn.execute(
        "SELECT side, reason_code, detail FROM exceptions WHERE run_id=?", (run_id,)
    ).fetchall()
    ties = [r for r in rows if r["reason_code"] == "AMBIGUOUS_TIE"]
    # no order has a clear winner (3 charges all score 1.0 for both) -> BOTH
    # orders go to review citing the full cluster, all 3 charges stay unmatched
    assert len(ties) == 2 and all(t["side"] == "order" for t in ties)
    assert all(t["detail"] == "candidates CHG-90001=1.000, CHG-90002=1.000, "
               "CHG-90003=1.000" for t in ties)
    strays = conn.execute(
        "SELECT c.source_charge_id FROM exceptions e JOIN processor_charges c"
        " ON c.id = e.charge_id WHERE e.run_id=? AND e.reason_code='UNMATCHED_CHARGE'",
        (run_id,)).fetchall()
    assert {"CHG-90001", "CHG-90002", "CHG-90003"} <= {s["source_charge_id"] for s in strays}
    n = conn.execute(
        "SELECT COUNT(*) c FROM matches m JOIN processor_charges c"
        " ON c.id = m.charge_id WHERE m.run_id=? AND c.source_charge_id IN"
        " ('CHG-90001','CHG-90002','CHG-90003')",
        (run_id,)).fetchone()["c"]
    assert n == 0


def test_planted_tolerance_band_boundary_and_low_confidence(conn, tmp_path):
    # +1% charge within 24h: amount_score 0.5, score exactly 0.75 -> auto-match
    # -1% charge at +30h: time 0.875, score 0.6875 -> LOW_CONFIDENCE
    _ingest_all(conn, generate(tmp_path, seed=42))
    conn.execute("INSERT INTO reconciliation_runs (params_json) VALUES ('{}')")
    run_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    from app.matcher import run_match
    run_match(conn, run_id)
    up = conn.execute(
        "SELECT m.amount_score, m.score FROM matches m JOIN processor_charges c"
        " ON c.id = m.charge_id WHERE c.source_charge_id='CHG-90004'").fetchone()
    assert up["amount_score"] == 0.5 and up["score"] == 0.75
    low = conn.execute(
        "SELECT reason_code FROM exceptions e JOIN platform_orders o ON o.id = e.order_id"
        " WHERE e.run_id=? AND o.source_order_id='ORD-90004'", (run_id,)).fetchone()
    assert low["reason_code"] == "LOW_CONFIDENCE"


def test_planted_fractional_cent_rounds_half_up(conn, tmp_path):
    # "79.995" -> 8000 cents on BOTH sides (Decimal half-up at ingest), exact match
    _ingest_all(conn, generate(tmp_path, seed=42))
    conn.execute("INSERT INTO reconciliation_runs (params_json) VALUES ('{}')")
    run_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    from app.matcher import run_match
    run_match(conn, run_id)
    for tbl, src, col in (("platform_orders", "ORD-90005", "source_order_id"),
                          ("processor_charges", "CHG-90006", "source_charge_id")):
        amt = conn.execute(
            f"SELECT amount_cents FROM {tbl} WHERE {col}=?", (src,)).fetchone()
        assert amt["amount_cents"] == 8000
    n = conn.execute(
        "SELECT COUNT(*) c FROM matches m JOIN processor_charges c ON c.id = m.charge_id"
        " WHERE c.source_charge_id='CHG-90006'").fetchone()["c"]
    assert n == 1


def test_planted_currency_mismatch_pair(conn, tmp_path):
    # EUR order vs USD charge, same email -> no candidate -> CURRENCY_MISMATCH
    _ingest_all(conn, generate(tmp_path, seed=42))
    conn.execute("INSERT INTO reconciliation_runs (params_json) VALUES ('{}')")
    run_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    from app.matcher import run_match
    run_match(conn, run_id)
    exc = conn.execute(
        "SELECT e.reason_code FROM exceptions e JOIN platform_orders o"
        " ON o.id = e.order_id WHERE e.run_id=? AND o.source_order_id='ORD-90006'",
        (run_id,)).fetchone()
    assert exc["reason_code"] == "CURRENCY_MISMATCH"
    # the charge side surfaces too: the USD charge matched no order
    stray = conn.execute(
        "SELECT e.reason_code FROM exceptions e JOIN processor_charges c"
        " ON c.id = e.charge_id WHERE e.run_id=? AND c.source_charge_id='CHG-90007'",
        (run_id,)).fetchone()
    assert stray["reason_code"] == "UNMATCHED_CHARGE"
