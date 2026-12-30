"""Net revenue (FX-converted) and the two output CSVs, per run.

Revenue reads ONLY the matches table — the matcher already admitted only
succeeded charges there, so refunds/failed can never leak into revenue.
"""
import csv
import io
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from app import config

MATCHED_HEADER = ["run_id", "order_source_id", "charge_source_id", "email",
                  "order_utc", "charge_utc", "gross_cents", "fee_cents",
                  "net_cents", "currency", "converted_gross_usd_cents",
                  "net_usd_cents", "email_score", "time_score", "amount_score",
                  "score"]
EXCEPTIONS_HEADER = ["run_id", "side", "source_id", "email", "amount_cents",
                     "currency", "reason_code", "detail"]


def net_revenue_usd_cents(charge_row) -> int:
    """Net USD cents: fee deducted in the charge currency, remainder converted
    at the static config rate, Decimal half-up to whole cents."""
    net_charge = charge_row["amount_cents"] - charge_row["fee_cents"]
    rate = Decimal(config.FX_TO_USD[charge_row["currency"]])
    return int((Decimal(net_charge) * rate).quantize(Decimal("1"),
                                                     rounding=ROUND_HALF_UP))


def build_outputs(conn, run_id: int, output_dir) -> dict:
    """Write both output CSVs for a run, record net revenue on the run row.

    Returns {"total_matched", "total_exceptions", "total_net_revenue_usd_cents"}.
    """
    matched = _matched_rows(conn, run_id)
    exc_rows = _exception_rows(conn, run_id)
    total = sum(net_revenue_usd_cents(r) for r in matched)
    conn.execute(
        "UPDATE reconciliation_runs SET total_net_revenue_usd_cents=? WHERE id=?",
        (total, run_id))
    conn.commit()

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "matched_transactions.csv").write_text(
        _to_csv(matched, MATCHED_HEADER, _match_csv_row), encoding="utf-8")
    (out / "exceptions_queue.csv").write_text(
        _to_csv(exc_rows, EXCEPTIONS_HEADER, _exc_csv_row), encoding="utf-8")
    return {"total_matched": len(matched), "total_exceptions": len(exc_rows),
            "total_net_revenue_usd_cents": total}


def run_csvs(conn, run_id: int) -> tuple:
    """(matched_csv_text, exceptions_csv_text) — same rows and headers as
    build_outputs writes, serialized for the API instead of the filesystem."""
    matched = _matched_rows(conn, run_id)
    exc_rows = _exception_rows(conn, run_id)
    return (_to_csv(matched, MATCHED_HEADER, _match_csv_row),
            _to_csv(exc_rows, EXCEPTIONS_HEADER, _exc_csv_row))


def _matched_rows(conn, run_id):
    return conn.execute(
        "SELECT m.run_id, o.source_order_id, c.source_charge_id,"
        " o.customer_email, o.order_ts_utc, c.charge_ts_utc, c.amount_cents,"
        " c.fee_cents, c.currency, c.converted_amount_cents,"
        " m.email_score, m.time_score, m.amount_score, m.score"
        " FROM matches m"
        " JOIN platform_orders o ON o.id = m.order_id"
        " JOIN processor_charges c ON c.id = m.charge_id"
        " WHERE m.run_id = ? ORDER BY m.id", (run_id,)).fetchall()


def _match_csv_row(r):
    net = r["amount_cents"] - r["fee_cents"]
    return {"run_id": r["run_id"], "order_source_id": r["source_order_id"],
            "charge_source_id": r["source_charge_id"],
            "email": r["customer_email"], "order_utc": r["order_ts_utc"],
            "charge_utc": r["charge_ts_utc"], "gross_cents": r["amount_cents"],
            "fee_cents": r["fee_cents"], "net_cents": net,
            "currency": r["currency"],
            "converted_gross_usd_cents": r["converted_amount_cents"],
            "net_usd_cents": net_revenue_usd_cents(r),
            "email_score": r["email_score"], "time_score": r["time_score"],
            "amount_score": r["amount_score"], "score": r["score"]}


def _exception_rows(conn, run_id):
    rows = []
    for e in conn.execute(
            "SELECT * FROM exceptions WHERE run_id = ? ORDER BY id", (run_id,)):
        if e["side"] == "order":
            src = conn.execute("SELECT * FROM platform_orders WHERE id=?",
                               (e["order_id"],)).fetchone()
        else:
            src = conn.execute("SELECT * FROM processor_charges WHERE id=?",
                               (e["charge_id"],)).fetchone()
        rows.append((e, src))
    return rows


def _exc_csv_row(pair):
    e, src = pair
    return {"run_id": e["run_id"], "side": e["side"],
            "source_id": src["source_order_id"] if e["side"] == "order"
            else src["source_charge_id"],
            "email": src["customer_email"],
            "amount_cents": src["amount_cents"], "currency": src["currency"],
            "reason_code": e["reason_code"], "detail": e["detail"]}


def _to_csv(rows, header, row_fn):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=header, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(row_fn(r))
    return buf.getvalue()