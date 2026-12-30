"""Project-wide tunables. No magic numbers in logic modules — everything lives here."""
import os

# --- Matching ---
EMAIL_MATCH_IS_GATE = True        # no email match -> never a candidate
TIME_FULL_SCORE_HOURS = 24       # perfect time score inside this window
TIME_TOLERANCE_HOURS = 72       # candidates outside this window are rejected
AMOUNT_TOLERANCE_PCT = 0.02     # amount within 2% still scores
W_TIME, W_AMOUNT = 0.5, 0.5      # weights: score = W_TIME*time + W_AMOUNT*amount
AUTO_MATCH_THRESHOLD = 0.75     # >= threshold -> auto-match
TIE_MARGIN = 0.10               # top1 - top2 < margin -> AMBIGUOUS_TIE

# --- FX (static table; production would pull daily rates) ---
REPORTING_CURRENCY = "USD"
FX_TO_USD = {"USD": "1", "EUR": "1.08", "GBP": "1.27"}   # Decimal strings

# --- Dataset shape (sample generator; planted rows add +6 orders/+7 charges on top) ---
N_ORDERS_MIN, N_ORDERS_MAX = 40, 60
N_CHARGES_MIN, N_CHARGES_MAX = 35, 55
ALT_EMAIL_PCT, NO_CHARGE_PCT = 0.15, 0.10
FEE_PCT = "0.029"                # processor cut, Decimal string
FEE_FIXED_CENTS = 30            # fixed per-charge fee

# --- Locations ---
# Vercel only allows writing under /tmp, and that space is cleared between instances.
_BASE = "/tmp/" if os.getenv("VERCEL") else ""
DB_PATH = _BASE + "reconciliation.db"
DATA_DIR = _BASE + "data"
OUTPUT_DIR = _BASE + "output"