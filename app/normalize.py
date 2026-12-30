"""Pure normalization helpers — no DB, no I/O. The only place timezone math happens."""
import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

def normalize_email(email: str) -> str:
    """Trim, NFKC-normalize, lowercase."""
    return unicodedata.normalize("NFKC", email.strip()).lower()

def to_utc(ts: str, tz_offset_minutes: int) -> datetime:
    """Parse a platform-local ISO timestamp plus its UTC offset -> aware UTC datetime."""
    local = datetime.fromisoformat(ts).replace(tzinfo=timezone.utc)
    return local - timedelta(minutes=tz_offset_minutes)

def parse_utc(ts: str) -> datetime:
    """Parse a stored ISO timestamp; naive strings are UTC by definition."""
    dt = datetime.fromisoformat(ts)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)

def cents(amount) -> int:
    """str/float -> integer cents, half-up. Floats go through str() so 29.99 never drifts."""
    d = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return int(d * 100)