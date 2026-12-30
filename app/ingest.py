"""CSV -> raw tables. Insert-only, idempotent, transactional per file.

Duplicate source IDs are ignored (idempotent re-ingest). Any other bad row —
for charges, a status outside succeeded|refunded|failed (schema CHECK);
anywhere, a missing column, a truncated line, or an unparseable amount —
raises ValueError("row N: <reason>") where N is the 1-based data-row number
(header excluded), and nothing from the failed file persists. File-level
errors (missing file, unreadable) propagate raw.
"""
import csv

from app import config
from app.normalize import cents, normalize_email, to_utc

# ON CONFLICT(<source id>) DO NOTHING: only duplicate-source conflicts are
# ignored — CHECK/NOT NULL violations still raise (INSERT OR IGNORE would
# swallow them and silently drop the row).
_INSERT_ORDER = """
INSERT INTO platform_orders
  (source_order_id, customer_email, amount_cents, currency,
   order_ts_local, tz_offset_minutes, order_ts_utc, status)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(source_order_id) DO NOTHING
"""

_INSERT_CHARGE = """
INSERT INTO processor_charges
  (source_charge_id, customer_email, amount_cents, currency, fee_cents,
   converted_amount_cents, converted_currency, status, charge_ts_utc)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(source_charge_id) DO NOTHING
"""


def ingest_orders(conn, csv_path) -> int:
    """Load an orders CSV. Returns the number of rows actually inserted."""
    return _ingest(conn, csv_path, _INSERT_ORDER, _order_params)


def ingest_charges(conn, csv_path) -> int:
    """Load a charges CSV. Same contract as ingest_orders."""
    return _ingest(conn, csv_path, _INSERT_CHARGE, _charge_params)


def _ingest(conn, csv_path, insert_sql, params_fn) -> int:
    before = conn.total_changes
    n = 0
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        try:
            for n, row in enumerate(csv.DictReader(f), start=1):
                conn.execute(insert_sql, params_fn(row))
        except (csv.Error, UnicodeDecodeError) as e:
            # raised while READING row n+1 (n is the last row that parsed)
            conn.rollback()
            raise ValueError(f"row {n + 1}: {e}") from e
        except Exception as e:  # any bad row value: rollback, fail with its number
            conn.rollback()
            raise ValueError(f"row {n}: {e}") from e
    conn.commit()
    return conn.total_changes - before


def _order_params(r):
    # currency must be in the FX table: the matcher only compares equality, so
    # an unvalidated CAD pair would match, then KeyError build_outputs mid-run
    if r["currency"] not in config.FX_TO_USD:
        raise ValueError(f"unsupported currency {r['currency']}")
    offset = int(r["tz_offset_minutes"])
    return (
        r["source_order_id"],
        normalize_email(r["customer_email"]),
        cents(r["amount"]),
        r["currency"],
        r["order_ts_local"],
        offset,
        to_utc(r["order_ts_local"], offset).isoformat(),
        r["status"],
    )


def _charge_params(r):
    if r["currency"] not in config.FX_TO_USD:
        raise ValueError(f"unsupported currency {r['currency']}")
    return (
        r["source_charge_id"],
        normalize_email(r["customer_email"]),
        cents(r["amount"]),
        r["currency"],
        int(r["fee_cents"]),
        int(r["converted_amount_cents"]),
        r["converted_currency"],
        r["status"],
        r["charge_ts_utc"],
    )