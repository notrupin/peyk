"""Calendar conversion and localized (English / Persian) timestamp formatting."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import i18n

PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
ASCII_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

JALALI_MONTHS = (
    "فروردین",
    "اردیبهشت",
    "خرداد",
    "تیر",
    "مرداد",
    "شهریور",
    "مهر",
    "آبان",
    "آذر",
    "دی",
    "بهمن",
    "اسفند",
)

# Python datetime.weekday(): Monday=0 .. Sunday=6
PERSIAN_WEEKDAYS = (
    "دوشنبه",
    "سه‌شنبه",
    "چهارشنبه",
    "پنج‌شنبه",
    "جمعه",
    "شنبه",
    "یک‌شنبه",
)

IRAN_TZ = timezone(timedelta(hours=3, minutes=30))


def normalize_digits(text: str) -> str:
    """Convert Persian and Arabic-Indic digits to ASCII digits."""
    return (text or "").translate(ASCII_DIGITS)


def to_persian_digits(value: str | int) -> str:
    """Convert ASCII digits in string or integer to Persian digits."""
    return str(value).translate(PERSIAN_DIGITS)


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    """Convert Gregorian date (year, month, day) to Jalali (year, month, day)."""
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        355666
        + (365 * gy)
        + ((gy2 + 3) // 4)
        - ((gy2 + 99) // 100)
        + ((gy2 + 399) // 400)
        + gd
        + g_d_m[gm - 1]
    )
    jy = -1595 + (33 * (days // 12053))
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + (days // 31)
        jd = 1 + (days % 31)
    else:
        jm = 7 + ((days - 186) // 30)
        jd = 1 + ((days - 186) % 30)
    return jy, jm, jd


def parse_timestamp(ts: int | float | str | None) -> datetime | None:
    """Parse Unix epoch seconds (or milliseconds) into local datetime."""
    if ts is None or ts == "":
        return None
    try:
        val = float(ts)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    # Handle millisecond timestamps gracefully if encountered
    if val > 1e12:
        val /= 1000.0
    try:
        return datetime.fromtimestamp(val).astimezone()
    except (OverflowError, OSError, ValueError):
        return None


def format_digits(value: str | int, lang: str | None = None) -> str:
    """Format digits using Persian numerals in `fa` mode, ASCII numerals in `en` mode."""
    active = lang or i18n.get_language()
    return to_persian_digits(value) if active == "fa" else str(value)


def format_message_time(ts: int | float | str | None, lang: str | None = None) -> str:
    """Format timestamp as HH:MM localized to the active language."""
    dt = parse_timestamp(ts)
    if dt is None:
        return ""
    return format_digits(dt.strftime("%H:%M"), lang)


def format_date_separator(ts: int | float | str | None, lang: str | None = None) -> str:
    """Format date separator in Jalali (fa) or Gregorian (en)."""
    dt = parse_timestamp(ts)
    if dt is None:
        return ""
    active = lang or i18n.get_language()
    if active == "fa":
        jy, jm, jd = gregorian_to_jalali(dt.year, dt.month, dt.day)
        weekday = PERSIAN_WEEKDAYS[dt.weekday()]
        month_name = JALALI_MONTHS[jm - 1]
        return f"{weekday}، {to_persian_digits(jd)} {month_name} {to_persian_digits(jy)}"
    return f"{dt.strftime('%a, %b')} {dt.day}, {dt.year}"


def format_chat_time(
    ts: int | float | str | None,
    now: datetime | None = None,
    lang: str | None = None,
) -> str:
    """Format compact chat-list timestamp (HH:MM, yesterday, weekday, or date)."""
    dt = parse_timestamp(ts)
    if dt is None:
        return ""
    active = lang or i18n.get_language()
    ref = now or datetime.now().astimezone()
    dt_date = dt.date()
    ref_date = ref.date()
    diff_days = (ref_date - dt_date).days
    if diff_days == 0:
        return format_digits(dt.strftime("%H:%M"), active)
    if diff_days == 1:
        return i18n.tr("yesterday", active)
    if 1 < diff_days < 7:
        return PERSIAN_WEEKDAYS[dt.weekday()] if active == "fa" else dt.strftime("%a")
    if active == "fa":
        jy, jm, jd = gregorian_to_jalali(dt.year, dt.month, dt.day)
        return to_persian_digits(f"{jy}/{jm}/{jd}")
    return dt.strftime("%Y/%m/%d")


def date_key(ts: int | float | str | None) -> tuple[int, int, int] | None:
    """Return local (year, month, day) tuple for grouping messages by day."""
    dt = parse_timestamp(ts)
    if dt is None:
        return None
    return (dt.year, dt.month, dt.day)
