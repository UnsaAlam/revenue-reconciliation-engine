"""Revenue: FX-converted net revenue and the two output CSVs."""
import csv

from tests.helpers import insert_charge, insert_order, insert_run

from app import revenue
from app.matcher import run_match


MATCHED_HEADER = ["run_id", "order_source_id", "charge_source_id", "email",
                  "order_utc", "charge_utc", "gross_cents", "fee_cents",
                  "net_cents", "currency", "converted_gross_usd_cents",
                  "net_usd_cents", "email_score", "time_score", "amount_score",
                  "score"]
EXCEPTIONS_HEADER = ["run_id", "side", "source_id", "email", "amount_cents",
                     "currency", "reason_code", "detail"]


def test_net_revenue_usd_passes_through_usd(conn):
    insert_charge(conn, "CHG-1", "a@x.com", 1999)
    conn.execute("UPDATE processor_charges SET fee_cents=88 WHERE source_charge_id='CHG-1'")
    row = conn.execute("SELECT * FROM processor_charges WHERE source_charge_id='CHG-1'").fetchone()
    assert revenue.net_revenue_usd_cents(row) == 1911


def test_net_revenue_usd_converts_eur_after_fee(conn):
    insert_charge(conn, "CHG-1", "a@x.com", 10000, currency="EUR")
    conn.execute("UPDATE processor_charges SET fee_cents=310 WHERE source_charge_id='CHG-1'")
    row = conn.execute("SELECT * FROM processor_charges WHERE source_charge_id='CHG-1'").fetchone()
    # (10000 - 310) EUR cents * 1.08 = 10465.2 USD cents -> 10465, half-up
    assert revenue.net_revenue_usd_cents(row) == 10465


def test_net_revenue_usd_converts_gbp_after_fee(conn):
    insert_charge(conn, "CHG-1", "a@x.com", 10000, currency="GBP")
    conn.execute("UPDATE processor_charges SET fee_cents=310 WHERE source_charge_id='CHG-1'")
    row = conn.execute("SELECT * FROM processor_charges WHERE source_charge_id='CHG-1'").fetchone()
    # (10000 - 310) * 1.27 = 12306.3 USD cents -> 12306
    assert revenue.net_revenue_usd_cents(row) == 12306


def test_net_revenue_usd_rounds_half_up_not_bankers(conn):
    # GBP net 150c * 1.27 = 190.5 -> 191 (half-up, as the spec names);
    # banker's rounding would say 190
    insert_charge(conn, "CHG-1", "a@x.com", 10000, currency="GBP")
    conn.execute("UPDATE processor_charges SET fee_cents=9850 WHERE source_charge_id='CHG-1'")
    row = conn.execute("SELECT * FROM processor_charges WHERE source_charge_id='CHG-1'").fetchone()
    assert revenue.net_revenue_usd_cents(row) == 191


def _seed_two_matches_one_each_side(conn):
    """USD + EUR matched pairs, one order-side and one charge-side exception,
    plus refunded/failed charges that must never touch revenue."""
    insert_order(conn, "ORD-1", "usd@x.com", 1999)
    insert_charge(conn, "CHG-1", "usd@x.com", 1999)  # fee 0 -> net 1999
    insert_order(conn, "ORD-2", "eur@x.com", 10000, currency="EUR")
    insert_charge(conn, "CHG-2", "eur@x.com", 10000, currency="EUR")  # net 10000*1.08
    insert_order(conn, "ORD-3", "lonely@x.com", 4999)          # no charge -> exception
    insert_charge(conn, "CHG-4", "stray@x.com", 2500)          # no order -> exception
    insert_charge(conn, "CHG-5", "usd@x.com", 1999, status="refunded")
    insert_charge(conn, "CHG-6", "eur@x.com", 10000, currency="EUR", status="failed")
    conn.execute("UPDATE processor_charges SET fee_cents=310 WHERE source_charge_id='CHG-2'")
    run_id = insert_run(conn)
    run_match(conn, run_id)
    return run_id


def test_build_outputs_summary_and_run_row(conn, tmp_path):
    run_id = _seed_two_matches_one_each_side(conn)
    summary = revenue.build_outputs(conn, run_id, tmp_path)
    # 2 matches, 2 exceptions (order-side lonely + charge-side stray)
    assert summary["total_matched"] == 2
    assert summary["total_exceptions"] == 2
    # USD net 1999 + EUR net (10000 - 310 fee) * 1.08 = 10465.2 -> 10465
    assert summary["total_net_revenue_usd_cents"] == 1999 + 10465
    row = conn.execute(
        "SELECT total_net_revenue_usd_cents FROM reconciliation_runs WHERE id=?",
        (run_id,)).fetchone()
    assert row["total_net_revenue_usd_cents"] == summary["total_net_revenue_usd_cents"]


def test_refunded_and_failed_charges_contribute_zero(conn, tmp_path):
    run_id = _seed_two_matches_one_each_side(conn)
    summary = revenue.build_outputs(conn, run_id, tmp_path)
    matched_text, _ = revenue.run_csvs(conn, run_id)
    assert "CHG-5" not in matched_text and "CHG-6" not in matched_text
    # only the two matched pairs fund revenue; refunds/failed never leak in
    assert summary["total_net_revenue_usd_cents"] == 1999 + 10465


def test_csvs_parse_back_with_exact_headers(conn, tmp_path):
    run_id = _seed_two_matches_one_each_side(conn)
    revenue.build_outputs(conn, run_id, tmp_path)
    with open(tmp_path / "matched_transactions.csv") as f:
        rows = list(csv.DictReader(f))
        assert list(rows[0].keys()) == MATCHED_HEADER
        usd = next(r for r in rows if r["charge_source_id"] == "CHG-1")
        assert usd["order_source_id"] == "ORD-1"
        assert usd["gross_cents"] == "1999" and usd["net_usd_cents"] == "1999"
        assert float(usd["score"]) == 1.0
    with open(tmp_path / "exceptions_queue.csv") as f:
        rows = list(csv.DictReader(f))
        assert list(rows[0].keys()) == EXCEPTIONS_HEADER
        ids = {r["source_id"] for r in rows}
        assert ids == {"ORD-3", "CHG-4"}


def test_run_csvs_match_written_files(conn, tmp_path):
    run_id = _seed_two_matches_one_each_side(conn)
    revenue.build_outputs(conn, run_id, tmp_path)
    matched_text, exc_text = revenue.run_csvs(conn, run_id)
    # byte-identical, not just same header — the API CSV must never diverge
    # from the written file for the same run
    assert (tmp_path / "matched_transactions.csv").read_text() == matched_text
    assert (tmp_path / "exceptions_queue.csv").read_text() == exc_text


def test_ambiguous_tie_details_survive_csv_round_trip(conn, tmp_path):
    # tie details contain commas ("candidates C2=1.000, C3=1.000") — DictWriter
    # must quote them and DictReader must parse them back intact
    insert_order(conn, "ORD-1", "tie@x.com", 1999)
    insert_charge(conn, "CHG-1", "tie@x.com", 1999)
    insert_charge(conn, "CHG-2", "tie@x.com", 1999)
    run_id = insert_run(conn)
    run_match(conn, run_id)
    revenue.build_outputs(conn, run_id, tmp_path)
    with open(tmp_path / "exceptions_queue.csv") as f:
        rows = list(csv.DictReader(f))
    # the two leftover charges get UNMATCHED_CHARGE rows too; the tie row is order-side
    tie = next(r for r in rows if r["side"] == "order")
    assert tie["reason_code"] == "AMBIGUOUS_TIE"
    assert tie["detail"] == "candidates CHG-1=1.000, CHG-2=1.000"


def test_empty_run_yields_zeros_and_header_only_csvs(conn, tmp_path):
    run_id = insert_run(conn)
    summary = revenue.build_outputs(conn, run_id, tmp_path)
    assert summary == {"total_matched": 0, "total_exceptions": 0,
                       "total_net_revenue_usd_cents": 0}
    matched_text, exc_text = revenue.run_csvs(conn, run_id)
    assert matched_text.strip() == ",".join(MATCHED_HEADER)
    assert exc_text.strip() == ",".join(EXCEPTIONS_HEADER)

def test_orders_only_run_yields_zero_revenue_and_chargeless_queue(conn, tmp_path):
    # all-orders-exception scenario: revenue 0, summary still exact
    insert_order(conn, "ORD-1", "a@x.com", 1999)
    insert_order(conn, "ORD-2", "b@x.com", 2999)
    run_id = insert_run(conn)
    from app.matcher import run_match
    run_match(conn, run_id)
    summary = revenue.build_outputs(conn, run_id, tmp_path)
    assert summary == {"total_matched": 0, "total_exceptions": 2,
                       "total_net_revenue_usd_cents": 0}
