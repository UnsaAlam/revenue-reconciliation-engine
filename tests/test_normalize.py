from app.normalize import normalize_email, to_utc, cents

def test_email_normalization():
    assert normalize_email("  Alice@Example.COM ") == "alice@example.com"

def test_email_nfkc_unicode():
    # fullwidth ＠ normalizes to @
    assert normalize_email("ａlice@example.com") == "alice@example.com"

def test_to_utc_applies_platform_offset():
    # platform wrote 2026-03-15 10:00 with +05:30 offset -> 04:30 UTC
    assert to_utc("2026-03-15 10:00:00", 330).utcoffset().total_seconds() == 0
    assert to_utc("2026-03-15 10:00:00", 330).hour == 4

def test_cents_rounding_half_up():
    assert cents("19.99") == 1999
    assert cents("0.005") == 1        # half-up, not banker's
    assert cents(29.99) == 2999       # float input must not drift