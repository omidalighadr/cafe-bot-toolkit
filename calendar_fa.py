"""Convert UTC storage timestamps to Iran's current solar Hijri calendar."""

from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

import jdatetime

from storage import DIGITS

IRAN = ZoneInfo("Asia/Tehran")
PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def fa(value):
    return str(value).translate(PERSIAN_DIGITS)


def display(utc_string):
    if not utc_string:
        return "—"
    local = datetime.fromisoformat(utc_string).astimezone(IRAN)
    date = jdatetime.date.fromgregorian(date=local.date())
    return fa(f"{date.year:04d}/{date.month:02d}/{date.day:02d} {local:%H:%M}")


def parse(value, *, end_of_day=False):
    raw = value.translate(DIGITS).strip().replace("-", "/")
    parts = raw.split()
    try:
        year, month, day = map(int, parts[0].split("/"))
        solar = jdatetime.date(year, month, day)
        if len(parts) == 1:
            clock = time(23, 59, 59) if end_of_day else time(0, 0)
        elif len(parts) == 2:
            hour, minute = map(int, parts[1].split(":"))
            clock = time(hour, minute)
        else:
            raise ValueError
        local = datetime.combine(solar.togregorian(), clock, tzinfo=IRAN)
    except (ValueError, IndexError, OverflowError):
        raise ValueError(
            "تاریخ شمسی را مانند ۱۴۰۵/۱۰/۰۵ یا ۱۴۰۵/۱۰/۰۵ ۱۸:۳۰ وارد کن."
        ) from None
    return local.astimezone(timezone.utc).isoformat(timespec="seconds")
