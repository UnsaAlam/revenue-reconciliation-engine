"""Sample data generator. Deterministic per seed. Plants every edge case the matcher must survive."""
import csv
import random
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from app import config
from app.normalize import cents

# Fixed anchor keeps byte-identical output per seed regardless of wall clock.
_ANCHOR = datetime(2026, 9, 1)
_FIRST_NAMES = ["alice", "bob", "carol", "dave", "erin", "frank", "grace", "henry"]
_LAST_NAMES = ["smith", "jones", "brown", "wilson", "davis", "moore", "clark", "reed"]
_PRICES = [49, 79, 129, 199, 299, 499, 999]
_TZ_OFFSETS = (-660, -480, -300, 0, 60, 330, 780)
_DRIFT_MIN_MINUTES = -2 * 60       # settlement lead / lag window: -2h..
_DRIFT_MAX_MINUTES = 30 * 60      # ..+30h after the order's UTC instant
_WINDOW_DAYS = 90


def _fmt_cents_str(amount_cents: int) -> str:
    return f"{amount_cents // 100}.{amount_cents % 100:02d}"


def generate(output_dir: str | Path, seed: int | None = None) -> tuple[Path, Path]:
    """Write orders.csv + charges.csv under output_dir; return (orders_path, charges_path)."""
    rng = random.Random(seed)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    n_orders = rng.randint(config.N_ORDERS_MIN, config.N_ORDERS_MAX)
    # Exact missing-count (not per-row Bernoulli) so n_charges always lands in bounds.
    n_missing = round(n_orders * config.NO_CHARGE_PCT)
    missing = set(rng.sample(range(n_orders), n_missing))

    orders = []
    for i in range(n_orders):
        first = rng.choice(_FIRST_NAMES)
        last = rng.choice(_LAST_NAMES)
        email = f"{first}.{last}{i}@example.com"
        if i < 3:  # guarantee every currency appears at least once
            currency = sorted(config.FX_TO_USD)[i]
        else:
            currency = rng.choice(sorted(config.FX_TO_USD))
        amount_cents = cents(f"{rng.choice(_PRICES)}.00")
        offset = rng.choice(_TZ_OFFSETS)
        local = _ANCHOR + timedelta(
            days=rng.randrange(_WINDOW_DAYS),
            minutes=rng.randrange(24 * 60),
        )
        orders.append({
            "source_order_id": f"ORD-{i:05d}",
            "customer_email": email,
            "amount": _fmt_cents_str(amount_cents),
            "currency": currency,
            "order_ts_local": local.isoformat(),
            "tz_offset_minutes": offset,
            "status": "paid",
        })

    n_charges = n_orders - n_missing
    n_alt = round(n_charges * config.ALT_EMAIL_PCT)
    alt_indices = set(rng.sample(sorted(set(range(n_orders)) - missing), n_alt))
    n_refunded = rng.randint(2, 3)
    n_failed = rng.randint(1, 2)
    marked = rng.sample(sorted(set(range(n_orders)) - missing),
                        n_refunded + n_failed)
    refunded = set(marked[:n_refunded])
    failed = set(marked[n_refunded:])

    charges = []
    for i, order in enumerate(orders):
        if i in missing:
            continue
        amount_cents = cents(order["amount"])
        fee_cents = int((Decimal(amount_cents) * Decimal(config.FEE_PCT)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP)) + config.FEE_FIXED_CENTS
        rate = Decimal(config.FX_TO_USD[order["currency"]])
        converted = (Decimal(order["amount"]) * rate).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP)
        utc = datetime.fromisoformat(order["order_ts_local"]) - timedelta(
            minutes=order["tz_offset_minutes"])
        charge_utc = utc + timedelta(minutes=rng.randint(
            _DRIFT_MIN_MINUTES, _DRIFT_MAX_MINUTES))
        status = ("refunded" if i in refunded
                  else "failed" if i in failed else "succeeded")
        email = order["customer_email"]
        if i in alt_indices:
            first, rest = email.split("@")[0].split(".", 1)
            email = f"{first[0]}{rest}@othermail.com"
        charges.append({
            "source_charge_id": f"CHG-{i:05d}",
            "customer_email": email,
            "amount": order["amount"],
            "currency": order["currency"],
            "fee_cents": fee_cents,
            "converted_amount_cents": int(converted * 100),
            "converted_currency": config.REPORTING_CURRENCY,
            "status": status,
            "charge_ts_utc": charge_utc.isoformat(),
        })

    # Planted edge cases the random body can't guarantee (Day-5 enrichment):
    # a 2-order/3-charge tie cluster, two +/-1% tolerance-band pairs, and a
    # fractional-cent pair. Constant rows appended after the random body, so
    # main-body counts stay seed-driven and output stays byte-deterministic.
    p_orders, p_charges = _planted_rows()
    orders.extend(p_orders)
    charges.extend(p_charges)

    orders_path = out / "orders.csv"
    charges_path = out / "charges.csv"
    _write_csv(orders_path, orders,
               ["source_order_id", "customer_email", "amount", "currency",
                "order_ts_local", "tz_offset_minutes", "status"])
    _write_csv(charges_path, charges,
               ["source_charge_id", "customer_email", "amount", "currency",
                "fee_cents", "converted_amount_cents", "converted_currency",
                "status", "charge_ts_utc"])
    return orders_path, charges_path


# planted-row counts (see _planted_rows) — total dataset = random body + these
N_PLANTED_ORDERS = 6
N_PLANTED_CHARGES = 7


def _planted_rows() -> tuple[list[dict], list[dict]]:
    """Deterministic planted rows: a shared-email tie cluster (2 orders, 3 equal
    charges all scoring 1.0 -> both AMBIGUOUS_TIE, all charges UNMATCHED_CHARGE),
    tolerance-band pairs (+1% inside 24h scores exactly 0.75 -> auto-match;
    -1% at +30h scores 0.6875 -> LOW_CONFIDENCE), a fractional-cent pair
    ("79.995" rounds half-up to 8000 cents at ingest), and a currency-mismatch
    pair (same email, EUR order vs USD charge -> CURRENCY_MISMATCH)."""
    def _order(src_id, email, amount, ts, currency="USD"):
        return {"source_order_id": src_id, "customer_email": email,
                "amount": amount, "currency": currency, "order_ts_local": ts,
                "tz_offset_minutes": 0, "status": "paid"}

    def _charge(src_id, email, amount, ts):
        amount_cents = cents(amount)
        fee = int((Decimal(amount_cents) * Decimal(config.FEE_PCT)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP)) + config.FEE_FIXED_CENTS
        converted = (Decimal(amount) * Decimal(
            config.FX_TO_USD["USD"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return {"source_charge_id": src_id, "customer_email": email,
                "amount": amount, "currency": "USD", "fee_cents": fee,
                "converted_amount_cents": int(converted * 100),
                "converted_currency": config.REPORTING_CURRENCY,
                "status": "succeeded", "charge_ts_utc": ts}

    orders = [
        _order("ORD-90001", "tie.customer@example.com", "199.00", "2026-09-01T10:00:00"),
        _order("ORD-90002", "tie.customer@example.com", "199.00", "2026-09-01T11:00:00"),
        _order("ORD-90003", "band.up@example.com", "249.00", "2026-09-01T10:00:00"),
        _order("ORD-90004", "band.down@example.com", "249.00", "2026-09-01T10:00:00"),
        _order("ORD-90005", "frac@example.com", "79.995", "2026-09-01T10:00:00"),
        _order("ORD-90006", "mismatch@example.com", "49.00", "2026-09-01T10:00:00",
               currency="EUR"),  # same email as CHG-90007, different currency
    ]
    charges = [
        _charge("CHG-90001", "tie.customer@example.com", "199.00", "2026-09-01T11:00:00"),
        _charge("CHG-90002", "tie.customer@example.com", "199.00", "2026-09-01T12:00:00"),
        _charge("CHG-90003", "tie.customer@example.com", "199.00", "2026-09-01T13:00:00"),
        _charge("CHG-90004", "band.up@example.com", "251.49", "2026-09-01T12:00:00"),
        _charge("CHG-90005", "band.down@example.com", "246.51", "2026-09-02T16:00:00"),
        _charge("CHG-90006", "frac@example.com", "79.995", "2026-09-01T11:00:00"),
        _charge("CHG-90007", "mismatch@example.com", "49.00", "2026-09-01T11:00:00"),
    ]
    return orders, charges


def _write_csv(path: Path, rows: list[dict], header: list[str]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)