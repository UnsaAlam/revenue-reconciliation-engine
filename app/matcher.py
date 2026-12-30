"""Confidence scoring and the matching engine. Every tunable comes from app/config."""
import json

from app import config
from app.normalize import parse_utc


# the matching thresholds run_match executes under — the audit row records
# exactly these, nothing more (revenue also reads live config, so snapshotting
# FX would claim a table that did not necessarily produce the recorded revenue)
_RUN_PARAM_KEYS = ("W_TIME", "W_AMOUNT", "AUTO_MATCH_THRESHOLD", "TIE_MARGIN",
                   "TIME_FULL_SCORE_HOURS", "TIME_TOLERANCE_HOURS",
                   "AMOUNT_TOLERANCE_PCT")


def create_run(conn) -> int:
    """Open a reconciliation run, snapshotting the thresholds in force from
    app/config. Returns id.

    run_match reads thresholds from live config at execution time, so the
    snapshot is honest as long as config isn't mutated between create_run and
    run_match. There is deliberately no params argument: an override would be
    recorded in the audit row without ever being in force.
    # ponytail: replay-from-snapshot is the upgrade path if runs must stay
    bit-reproducible across config changes — config is static per process here.
    """
    snapshot = {k: getattr(config, k) for k in _RUN_PARAM_KEYS}
    cur = conn.execute(
        "INSERT INTO reconciliation_runs (params_json) VALUES (?)",
        (json.dumps(snapshot, sort_keys=True),))
    conn.commit()
    return cur.lastrowid


def time_score(dt_hours: float) -> float:
    """1.0 within TIME_FULL_SCORE_HOURS, linear decay to 0.0 at TIME_TOLERANCE_HOURS."""
    if dt_hours <= config.TIME_FULL_SCORE_HOURS:
        return 1.0
    if dt_hours >= config.TIME_TOLERANCE_HOURS:
        return 0.0
    span = config.TIME_TOLERANCE_HOURS - config.TIME_FULL_SCORE_HOURS
    return 1.0 - (dt_hours - config.TIME_FULL_SCORE_HOURS) / span


def amount_score(order_cents: int, charge_cents: int) -> float:
    """1.0 exact, 0.5 within AMOUNT_TOLERANCE_PCT (inclusive), 0.0 outside."""
    if order_cents == charge_cents:
        return 1.0
    diff = abs(order_cents - charge_cents) / max(order_cents, 1)
    return 0.5 if diff <= config.AMOUNT_TOLERANCE_PCT else 0.0


def score_pair(order_row, charge_row) -> tuple:
    """(time_score, amount_score, weighted total) for one candidate pair."""
    dt_hours = abs(parse_utc(charge_row["charge_ts_utc"])
                   - parse_utc(order_row["order_ts_utc"])).total_seconds() / 3600
    t = time_score(dt_hours)
    a = amount_score(order_row["amount_cents"], charge_row["amount_cents"])
    return t, a, config.W_TIME * t + config.W_AMOUNT * a


def run_match(conn, run_id: int) -> dict:
    """Match orders to succeeded charges for one run; persist matches + typed exceptions.

    Returns {"matched": n, "exceptions": n, "dispositions": {code: count}}.
    """
    orders = conn.execute("SELECT * FROM platform_orders").fetchall()
    succeeded = conn.execute(
        "SELECT * FROM processor_charges WHERE status = 'succeeded'").fetchall()

    # candidates per order: same email (gate), same currency, within time tolerance
    # ponytail: O(orders x charges) in-Python scan — fine at ~50 rows; SQL join
    # with indexes if datasets grow
    cand = {}
    for o in orders:
        otime = parse_utc(o["order_ts_utc"])
        lst = []
        for c in succeeded:
            if (c["customer_email"] == o["customer_email"]
                    and c["currency"] == o["currency"]
                    and _hours_between(otime, c) <= config.TIME_TOLERANCE_HOURS):
                lst.append((*score_pair(o, c), c))
        cand[o["id"]] = sorted(lst, key=lambda x: (-x[2], x[3]["id"]))

    # greedy one-to-one with fallback: each round the best clear claim wins;
    # the claimed charge is removed from every remaining order's candidates
    # (a claim can dissolve a tie), and dispositions are final only once no
    # claim is possible
    matched = {}        # order_id -> (t, a, score, charge)
    claimed_by = {}     # charge_id -> order
    pending = {}        # order_id -> (reason_code, detail)
    lost_claims = {}    # order_id -> [source_charge_id the order was beaten to]
    pool = {o["id"]: o for o in orders}
    while pool:
        best_seeker = None   # (score, order, best)
        for oid in sorted(pool):
            lst = cand[oid]
            if not lst:
                continue
            best = lst[0]
            second = lst[1][2] if len(lst) > 1 else None
            if best[2] >= config.AUTO_MATCH_THRESHOLD and (
                    second is None or best[2] - second >= config.TIE_MARGIN - 1e-9):
                if best_seeker is None or best[2] > best_seeker[0]:
                    best_seeker = (best[2], pool[oid], best)
        if best_seeker is None:
            break   # no claim possible: every remaining disposition is final
        _, o, best = best_seeker
        matched[o["id"]] = best
        claimed_by[best[3]["id"]] = o
        del pool[o["id"]]
        for oid in pool:
            kept = [x for x in cand[oid] if x[3]["id"] != best[3]["id"]]
            if len(kept) != len(cand[oid]):
                lost_claims.setdefault(oid, []).append(best[3]["source_charge_id"])
                cand[oid] = kept

    # final dispositions for every unmatched order
    for oid, o in pool.items():
        lst = cand[oid]
        if not lst:
            if oid in lost_claims:
                pending[oid] = ("NO_MATCHING_CHARGE",
                    "all candidates claimed by other orders: "
                    + ", ".join(lost_claims[oid]))
            else:
                pending[oid] = _no_candidate_reason(conn, o)
            continue
        best = lst[0]
        second = lst[1][2] if len(lst) > 1 else None
        if second is not None and best[2] - second < config.TIE_MARGIN - 1e-9:
            tied = [x for x in lst if best[2] - x[2] < config.TIE_MARGIN]
            pending[oid] = ("AMBIGUOUS_TIE", "candidates " + ", ".join(
                f"{x[3]['source_charge_id']}={x[2]:.3f}" for x in tied))
        else:
            pending[oid] = ("LOW_CONFIDENCE",
                f"best {best[3]['source_charge_id']} score={best[2]:.3f} "
                f"(time={best[0]:.3f} amount={best[1]:.3f}) "
                f"below {config.AUTO_MATCH_THRESHOLD}")

    # persist
    dispositions = {}
    exceptions = 0
    for o in orders:
        if o["id"] in matched:
            t, a, s, c = matched[o["id"]]
            conn.execute(
                "INSERT INTO matches (run_id, order_id, charge_id, email_score,"
                " time_score, amount_score, score) VALUES (?,?,?,?,?,?,?)",
                (run_id, o["id"], c["id"], 1.0, t, a, s))
            dispositions["matched"] = dispositions.get("matched", 0) + 1
        else:
            code, detail = pending[o["id"]]
            conn.execute(
                "INSERT INTO exceptions (run_id, side, order_id, reason_code, detail)"
                " VALUES (?, 'order', ?, ?, ?)", (run_id, o["id"], code, detail))
            dispositions[code] = dispositions.get(code, 0) + 1
            exceptions += 1
    for c in succeeded:
        if c["id"] not in claimed_by:
            conn.execute(
                "INSERT INTO exceptions (run_id, side, charge_id, reason_code, detail)"
                " VALUES (?, 'charge', ?, 'UNMATCHED_CHARGE',"
                " 'succeeded charge matched no order')", (run_id, c["id"]))
            dispositions["UNMATCHED_CHARGE"] = dispositions.get("UNMATCHED_CHARGE", 0) + 1
            exceptions += 1

    total_charges = conn.execute(
        "SELECT COUNT(*) c FROM processor_charges").fetchone()["c"]
    conn.execute(
        "UPDATE reconciliation_runs SET total_orders=?, total_charges=?,"
        " matched_count=?, exceptions_count=? WHERE id=?",
        (len(orders), total_charges, len(matched), exceptions, run_id))
    conn.commit()
    return {"matched": len(matched), "exceptions": exceptions,
            "dispositions": dispositions}


def _hours_between(order_time, charge):
    return abs((parse_utc(charge["charge_ts_utc"]) - order_time).total_seconds()) / 3600


def _no_candidate_reason(conn, order):
    """Typed reason for an order with no candidates. Priority per ERD: refunded/failed
    beats currency mismatch beats none."""
    otime = parse_utc(order["order_ts_utc"])
    nearby = [c for c in conn.execute(
        "SELECT * FROM processor_charges WHERE customer_email = ?",
        (order["customer_email"],)).fetchall()
        if _hours_between(otime, c) <= config.TIME_TOLERANCE_HOURS]
    non_succeeded = [c for c in nearby if c["status"] != "succeeded"]
    if non_succeeded:
        return ("REFUNDED_OR_FAILED_CHARGE", "non-succeeded charge(s): " + ", ".join(
            c["source_charge_id"] for c in non_succeeded))
    diff_currency = [c for c in nearby if c["currency"] != order["currency"]]
    if diff_currency:
        return ("CURRENCY_MISMATCH", "same-email charge in another currency: " + ", ".join(
            f"{c['source_charge_id']} ({c['currency']})" for c in diff_currency))
    return ("NO_MATCHING_CHARGE",
            "no charge on this email within the time tolerance")