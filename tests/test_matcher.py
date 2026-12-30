"""Scoring functions: time decay, amount tolerance, weighted pair score."""
import json

from tests.helpers import insert_charge, insert_order, insert_run

from app import config
from app.matcher import amount_score, create_run, run_match, score_pair, time_score


def test_time_score_full_within_24h():
    assert time_score(3) == 1.0
    assert time_score(24) == 1.0  # exact boundary


def test_time_score_linear_decay_between_24_and_72():
    assert abs(time_score(48) - 0.5) < 1e-9


def test_time_score_zero_at_and_beyond_tolerance():
    assert time_score(72) == 0.0  # exact boundary
    assert time_score(73) == 0.0


def test_amount_score_exact():
    assert amount_score(1999, 1999) == 1.0


def test_amount_score_within_tolerance():
    assert amount_score(10000, 10150) == 0.5  # 1.5% inside
    assert amount_score(10000, 10200) == 0.5  # exactly 2%, inclusive


def test_amount_score_outside_tolerance():
    assert amount_score(10000, 10500) == 0.0  # 5% outside
    assert amount_score(10000, 10201) == 0.0  # just past 2%


def test_score_pair_identical_one_hour_apart():
    order = {"amount_cents": 1999, "order_ts_utc": "2026-01-01 12:00:00+00:00"}
    charge = {"amount_cents": 1999, "charge_ts_utc": "2026-01-01 13:00:00+00:00"}
    t, a, total = score_pair(order, charge)
    assert (t, a, total) == (1.0, 1.0, 1.0)


def test_score_pair_uses_parse_utc_on_naive_strings():
    order = {"amount_cents": 10000, "order_ts_utc": "2026-01-01 12:00:00"}
    charge = {"amount_cents": 10150, "charge_ts_utc": "2026-01-04 12:00:00"}  # 72h
    t, a, total = score_pair(order, charge)
    assert t == 0.0
    assert a == 0.5
    assert abs(total - 0.25) < 1e-9


# --- run_match: hand-built fixtures, never datagen ---

def _order_exception(conn, run_id):
    return conn.execute(
        "SELECT * FROM exceptions WHERE run_id=? AND side='order'", (run_id,)
    ).fetchone()


def _charge_exception(conn, run_id, charge_id):
    return conn.execute(
        "SELECT * FROM exceptions WHERE run_id=? AND charge_id=?", (run_id, charge_id)
    ).fetchone()


def test_match_persists_full_scoring_vector(conn):
    oid = insert_order(conn, "ORD-1", "a@x.com", 1999)
    cid = insert_charge(conn, "CHG-1", "a@x.com", 1999)
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 1 and result["exceptions"] == 0
    m = conn.execute("SELECT * FROM matches WHERE run_id=?", (run_id,)).fetchone()
    assert (m["order_id"], m["charge_id"]) == (oid, cid)
    assert m["email_score"] == 1.0
    assert m["time_score"] == 1.0
    assert m["amount_score"] == 1.0
    assert m["score"] == 1.0


def test_ambiguous_tie_sends_order_to_review(conn):
    insert_order(conn, "ORD-1", "a@x.com", 1999)
    insert_charge(conn, "CHG-1", "a@x.com", 1999, ts_utc="2026-01-01 13:00:00")
    insert_charge(conn, "CHG-2", "a@x.com", 1999, ts_utc="2026-01-01 12:30:00")
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 0
    exc = _order_exception(conn, run_id)
    assert exc["reason_code"] == "AMBIGUOUS_TIE"
    assert "CHG-1" in exc["detail"] and "CHG-2" in exc["detail"]
    # both competing charges surface for the reviewer too
    assert result["dispositions"]["UNMATCHED_CHARGE"] == 2


def test_low_confidence_below_threshold(conn):
    insert_order(conn, "ORD-1", "a@x.com", 10000)
    insert_charge(conn, "CHG-1", "a@x.com", 9000)  # 10% off -> amount 0.0, score 0.5
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 0
    exc = _order_exception(conn, run_id)
    assert exc["reason_code"] == "LOW_CONFIDENCE"
    assert "score=0.500" in exc["detail"]


def test_greedy_one_to_one_charge_never_pays_twice(conn):
    insert_order(conn, "ORD-1", "a@x.com", 1999)
    insert_order(conn, "ORD-2", "a@x.com", 1999)
    insert_charge(conn, "CHG-1", "a@x.com", 1999)  # equally best for both orders
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 1
    m = conn.execute("SELECT * FROM matches WHERE run_id=?", (run_id,)).fetchone()
    assert m["order_id"] == 1  # deterministic: equal scores -> lower order id wins
    # the losing order lands in review, told where its candidate went
    exc = _order_exception(conn, run_id)
    assert exc["order_id"] == 2
    assert exc["reason_code"] == "NO_MATCHING_CHARGE"
    assert "claimed" in exc["detail"]


def test_greedy_falls_back_to_next_best_candidate(conn):
    insert_order(conn, "ORD-1", "a@x.com", 1999)  # 12:00
    insert_order(conn, "ORD-2", "a@x.com", 1999)  # 12:00
    insert_charge(conn, "CHG-1", "a@x.com", 1999)  # 13:00 -> 1.0 for both
    insert_charge(conn, "CHG-2", "a@x.com", 1999,
                  ts_utc="2026-01-03 00:00:00")  # 36h -> 0.875, clear runner-up
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    # ORD-1 takes CHG-1; ORD-2 must fall back to its qualifying CHG-2, not hit review
    assert result["matched"] == 2
    assert result["exceptions"] == 0
    pair = conn.execute(
        "SELECT m.order_id, m.charge_id FROM matches m WHERE m.run_id=?", (run_id,))
    assert {(r["order_id"], r["charge_id"]) for r in pair} == {(1, 1), (2, 2)}


def test_tie_margin_at_exact_boundary_is_clear(conn):
    # CHG-1 28.8h away (score 0.9) vs CHG-2 38.4h away (score 0.7): margin is
    # mathematically exactly TIE_MARGIN — and in floats it lands just BELOW
    # 0.10 (0.09999999999999998), so only the epsilon guard keeps this clear
    insert_order(conn, "ORD-1", "a@x.com", 1999)  # 12:00
    insert_charge(conn, "CHG-1", "a@x.com", 1999, ts_utc="2026-01-02 16:48:00")
    insert_charge(conn, "CHG-2", "a@x.com", 1999, ts_utc="2026-01-03 02:24:00")
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 1
    m = conn.execute("SELECT * FROM matches WHERE run_id=?", (run_id,)).fetchone()
    assert m["charge_id"] == 1  # the better candidate wins, boundary counts as clear


def test_tie_margin_one_past_boundary_is_ambiguous(conn):
    insert_order(conn, "ORD-1", "a@x.com", 1999)  # 12:00
    insert_charge(conn, "CHG-1", "a@x.com", 1999, ts_utc="2026-01-02 16:48:00")  # 0.9
    insert_charge(conn, "CHG-2", "a@x.com", 1999,
                  ts_utc="2026-01-03 02:23:00")  # one minute closer -> margin < 0.10
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 0
    assert _order_exception(conn, run_id)["reason_code"] == "AMBIGUOUS_TIE"


def test_tie_dissolved_by_claim_falls_back_to_runner_up(conn):
    # ORD-1 is ambiguous between CHG-1 and CHG-2 (both 0.9); ORD-2 is a perfect
    # match for CHG-1 (1.0). Once ORD-2 claims CHG-1 the tie dissolves and
    # ORD-1 must fall back to CHG-2 — not be flushed to review citing a charge
    # that no longer exists.
    insert_order(conn, "ORD-1", "a@x.com", 1999, ts_utc="2026-01-02 22:36:00")
    insert_order(conn, "ORD-2", "a@x.com", 1999)  # 12:00 Jan 1
    insert_charge(conn, "CHG-1", "a@x.com", 1999)  # 13:00 -> 1.0 for ORD-2, 0.9 for ORD-1
    insert_charge(conn, "CHG-2", "a@x.com", 1999,
                  ts_utc="2026-01-04 08:12:00")  # 33.6h after ORD-1 -> 0.9
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 2
    assert result["exceptions"] == 0


def test_alternate_email_never_forced_match(conn):
    insert_order(conn, "ORD-1", "alice@primary.com", 1999)
    insert_charge(conn, "CHG-1", "asmith@othermail.com", 1999)  # same person, alt address
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 0
    assert _order_exception(conn, run_id)["reason_code"] == "NO_MATCHING_CHARGE"
    assert _charge_exception(conn, run_id, 1)["reason_code"] == "UNMATCHED_CHARGE"


def test_refunded_only_charge(conn):
    insert_order(conn, "ORD-1", "a@x.com", 1999)
    insert_charge(conn, "CHG-1", "a@x.com", 1999, status="refunded")
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 0
    exc = _order_exception(conn, run_id)
    assert exc["reason_code"] == "REFUNDED_OR_FAILED_CHARGE"


def test_currency_mismatch_flags_both_sides(conn):
    insert_order(conn, "ORD-1", "a@x.com", 1999, currency="USD")
    insert_charge(conn, "CHG-1", "a@x.com", 1999, currency="EUR")
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 0
    assert _order_exception(conn, run_id)["reason_code"] == "CURRENCY_MISMATCH"
    assert _charge_exception(conn, run_id, 1)["reason_code"] == "UNMATCHED_CHARGE"


def test_succeeded_charge_with_no_order(conn):
    insert_charge(conn, "CHG-1", "nobody@x.com", 1999)
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 0
    assert result["dispositions"]["UNMATCHED_CHARGE"] == 1
    assert _charge_exception(conn, run_id, 1)["reason_code"] == "UNMATCHED_CHARGE"


def test_no_matching_charge(conn):
    insert_order(conn, "ORD-1", "a@x.com", 1999)
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 0
    assert _order_exception(conn, run_id)["reason_code"] == "NO_MATCHING_CHARGE"


def test_run_row_counts_updated(conn):
    insert_order(conn, "ORD-1", "a@x.com", 1999)
    insert_order(conn, "ORD-2", "b@x.com", 2999)  # no charge -> exception
    insert_charge(conn, "CHG-1", "a@x.com", 1999)
    insert_charge(conn, "CHG-2", "z@x.com", 4999)  # no order -> exception
    run_id = insert_run(conn)
    run_match(conn, run_id)
    row = conn.execute(
        "SELECT * FROM reconciliation_runs WHERE id=?", (run_id,)
    ).fetchone()
    assert row["total_orders"] == 2
    assert row["total_charges"] == 2
    assert row["matched_count"] == 1
    assert row["exceptions_count"] == 2


# --- create_run: isolated, comparable runs ---

def test_create_run_snapshots_matching_tunables_only(conn):
    # run_match AND revenue both read live config, so snapshotting FX would
    # record a table that did not necessarily produce the recorded revenue —
    # the audit row snapshots exactly the matching thresholds, nothing more
    run_id = create_run(conn)
    row = conn.execute(
        "SELECT * FROM reconciliation_runs WHERE id=?", (run_id,)).fetchone()
    snapshot = json.loads(row["params_json"])
    assert set(snapshot) == {"W_TIME", "W_AMOUNT", "AUTO_MATCH_THRESHOLD",
                             "TIE_MARGIN", "TIME_FULL_SCORE_HOURS",
                             "TIME_TOLERANCE_HOURS", "AMOUNT_TOLERANCE_PCT"}
    assert snapshot["AUTO_MATCH_THRESHOLD"] == config.AUTO_MATCH_THRESHOLD
    assert snapshot["TIE_MARGIN"] == config.TIE_MARGIN


def test_create_run_snapshot_is_byte_stable(conn):
    first = create_run(conn)
    second = create_run(conn)
    p1 = conn.execute(
        "SELECT params_json FROM reconciliation_runs WHERE id=?", (first,)).fetchone()
    p2 = conn.execute(
        "SELECT params_json FROM reconciliation_runs WHERE id=?", (second,)).fetchone()
    assert p1["params_json"] == p2["params_json"]


def test_two_runs_coexist_and_are_comparable(conn):
    insert_order(conn, "ORD-1", "a@x.com", 1999)
    insert_charge(conn, "CHG-1", "a@x.com", 1999)
    r1, r2 = insert_run(conn), insert_run(conn)
    result1 = run_match(conn, r1)
    result2 = run_match(conn, r2)
    assert result1 == result2  # identical raw data + params -> identical outcomes
    assert conn.execute(
        "SELECT COUNT(*) c FROM matches WHERE run_id=?", (r1,)).fetchone()["c"] == 1
    assert conn.execute(
        "SELECT COUNT(*) c FROM matches WHERE run_id=?", (r2,)).fetchone()["c"] == 1
    # a match in run 2 never touches run 1's rows
    m1 = conn.execute(
        "SELECT order_id, charge_id FROM matches WHERE run_id=?", (r1,)).fetchone()
    m2 = conn.execute(
        "SELECT order_id, charge_id FROM matches WHERE run_id=?", (r2,)).fetchone()
    assert (m1["order_id"], m1["charge_id"]) == (m2["order_id"], m2["charge_id"])

# --- Day-5 edge-case hardening ---

def test_empty_tables_run_completes(conn):
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    row = conn.execute(
        "SELECT * FROM reconciliation_runs WHERE id=?", (run_id,)).fetchone()
    assert result["matched"] == 0 and result["exceptions"] == 0
    assert row["matched_count"] == 0 and row["exceptions_count"] == 0


def test_charges_only_all_unmatched(conn):
    insert_charge(conn, "CHG-1", "a@x.com", 1999)
    insert_charge(conn, "CHG-2", "b@x.com", 2999)
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 0 and result["exceptions"] == 2
    assert _charge_exception(conn, run_id, 1)["reason_code"] == "UNMATCHED_CHARGE"
    assert _charge_exception(conn, run_id, 2)["reason_code"] == "UNMATCHED_CHARGE"


def test_orders_only_all_no_matching_charge(conn):
    # every order exceptional, nothing charge-side, revenue stays 0
    insert_order(conn, "ORD-1", "a@x.com", 1999)
    insert_order(conn, "ORD-2", "b@x.com", 2999)
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 0 and result["exceptions"] == 2
    assert _order_exception(conn, run_id)["reason_code"] == "NO_MATCHING_CHARGE"
    assert conn.execute("SELECT COUNT(*) c FROM exceptions WHERE side='charge'",
                        ).fetchone()["c"] == 0
    # revenue reads matches only: no matches -> 0
    from app.revenue import run_csvs
    assert run_csvs(conn, run_id)[0].count("\n") == 1  # header only


def test_zero_amount_order_matches_zero_amount_charge(conn):
    insert_order(conn, "ORD-1", "a@x.com", 0)
    insert_charge(conn, "CHG-1", "a@x.com", 0)
    run_id = insert_run(conn)
    result = run_match(conn, run_id)
    assert result["matched"] == 1
    m = conn.execute("SELECT amount_score, score FROM matches").fetchone()
    assert m["amount_score"] == 1.0 and m["score"] == 1.0


def test_zero_amount_order_versus_real_charge_is_low_confidence(conn):
    # deviation measured against max(order_cents, 1): 1999 cents off a 0-cent
    # order is not a 2% miss, it is total -> below threshold, never guessed
    insert_order(conn, "ORD-1", "a@x.com", 0)
    insert_charge(conn, "CHG-1", "a@x.com", 1999)
    run_id = insert_run(conn)
    run_match(conn, run_id)
    assert _order_exception(conn, run_id)["reason_code"] == "LOW_CONFIDENCE"


def test_charge_exactly_72h_away_is_low_confidence_not_crash(conn):
    # boundary: exactly TIME_TOLERANCE_HOURS -> time_score 0.0, still a candidate
    insert_order(conn, "ORD-1", "a@x.com", 1999, ts_utc="2026-01-01 12:00:00")
    insert_charge(conn, "CHG-1", "a@x.com", 1999, ts_utc="2026-01-04 12:00:00")
    run_id = insert_run(conn)
    run_match(conn, run_id)
    exc = _order_exception(conn, run_id)
    assert exc["reason_code"] == "LOW_CONFIDENCE"
    m = conn.execute(
        "SELECT time_score, amount_score, score FROM matches WHERE run_id=?",
        (run_id,)).fetchone()
    assert m is None  # below threshold -> never matched, vector lives in the detail
