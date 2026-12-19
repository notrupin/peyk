"""Tests for Jalali date conversion and Persian formatting."""

from datetime import datetime, timezone

from src import jalali


def test_gregorian_to_jalali_known_dates() -> None:
    # Observed directly in my.shad.ir session on 2026-11-25: 1405/09/04 (چهارشنبه، 4 آذر 1405)
    assert jalali.gregorian_to_jalali(2026, 11, 25) == (1405, 9, 4)
    # Nowruz 1405
    assert jalali.gregorian_to_jalali(2026, 3, 21) == (1405, 1, 1)
    # Nowruz 1400
    assert jalali.gregorian_to_jalali(2021, 3, 21) == (1400, 1, 1)


def test_digit_normalization() -> None:
    assert jalali.normalize_digits("۰۹۱۲۳۴۵۶۷۸۹") == "09123456789"
    assert jalali.normalize_digits("٠١٢٣٤٥٦٧٨٩") == "0123456789"
    assert jalali.to_persian_digits("1405/09/04") == "۱۴۰۵/۰۹/۰۴"


def test_format_chat_time_relative() -> None:
    now = datetime(2026, 11, 25, 23, 30, tzinfo=jalali.IRAN_TZ).astimezone()
    same_day = int(datetime(2026, 11, 25, 14, 5, tzinfo=jalali.IRAN_TZ).timestamp())
    yesterday = int(datetime(2026, 11, 24, 18, 0, tzinfo=jalali.IRAN_TZ).timestamp())
    older = int(datetime(2026, 11, 10, 10, 0, tzinfo=jalali.IRAN_TZ).timestamp())

    assert ":" in jalali.format_chat_time(same_day, now=now, lang="fa")
    assert jalali.format_chat_time(yesterday, now=now, lang="fa") == "دیروز"
    assert "/" in jalali.format_chat_time(older, now=now, lang="fa")

    assert ":" in jalali.format_chat_time(same_day, now=now, lang="en")
    assert jalali.format_chat_time(yesterday, now=now, lang="en") == "Yesterday"
    assert "/" in jalali.format_chat_time(older, now=now, lang="en")
    assert "Nov" in jalali.format_date_separator(same_day, lang="en")
    assert "آذر" in jalali.format_date_separator(same_day, lang="fa")
