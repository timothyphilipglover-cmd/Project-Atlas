from datetime import date, datetime, timezone

from market_intelligence.calendars import CRYPTO, calendar_for


def test_us_calendar_skips_weekends_and_holidays():
    cal = calendar_for("stock", "XNAS")
    assert cal.is_session(date(2025, 7, 3))
    assert not cal.is_session(date(2025, 7, 4))  # Independence Day
    assert not cal.is_session(date(2025, 7, 5))  # Saturday
    assert not cal.is_session(date(2025, 1, 9))  # national day of mourning
    assert cal.verified


def test_add_sessions_crosses_weekend_and_holiday():
    cal = calendar_for("stock", "XNYS")
    assert cal.add_sessions(date(2025, 7, 3), 1) == date(2025, 7, 7)
    assert cal.add_sessions(date(2025, 7, 3), 5) == date(2025, 7, 11)


def test_session_close_is_utc_and_dst_aware():
    cal = calendar_for("stock", "XNAS")
    assert cal.session_close_utc(date(2025, 1, 15)) == datetime(2025, 1, 15, 21, 0, tzinfo=timezone.utc)
    assert cal.session_close_utc(date(2025, 7, 15)) == datetime(2025, 7, 15, 20, 0, tzinfo=timezone.utc)


def test_last_completed_session_before_and_after_close():
    cal = calendar_for("stock", "XNAS")
    before = datetime(2025, 7, 15, 19, 59, tzinfo=timezone.utc)
    after = datetime(2025, 7, 15, 20, 0, tzinfo=timezone.utc)
    assert cal.last_completed_session(before) == date(2025, 7, 14)
    assert cal.last_completed_session(after) == date(2025, 7, 15)


def test_crypto_is_continuous_utc_days():
    assert CRYPTO.is_session(date(2025, 7, 5))
    assert CRYPTO.add_sessions(date(2025, 7, 3), 5) == date(2025, 7, 8)
    now = datetime(2025, 7, 5, 12, 0, tzinfo=timezone.utc)
    assert CRYPTO.last_completed_session(now) == date(2025, 7, 4)


def test_unverified_venues_are_marked():
    # cal-2026.12.12: XETR is verified for 2026–2028 only (was wholly unverified in cal-v1).
    xetr = calendar_for("stock", "XETR")
    assert xetr.state(date(2026, 6, 1)) == "open" and xetr.state(date(2025, 6, 2)) == "unknown"
    assert not calendar_for("stock", "XTKS").verified
    assert "unverified" in calendar_for("stock", "XTKS").note
    assert "approximation" in calendar_for("stock", "ZZZZ").note
