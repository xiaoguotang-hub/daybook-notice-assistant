"""Fixed-zone, integer-minute time helpers for the planner.

All arithmetic in the scheduling core uses "absolute minutes" (Unix epoch
minutes, floored).  Display and input are always Asia/Shanghai.  Interval
boundaries are left-closed, right-open.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone

TIME_ZONE = "Asia/Shanghai"
# China has used UTC+08:00 without DST since 1991.  A fixed offset avoids a
# dependency on the optional ``tzdata`` package on Windows (the project's
# existing SHANGHAI zone is likewise timezone(timedelta(hours=8))).
TZ = timezone(timedelta(hours=8), TIME_ZONE)
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_CLOCK_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class TimeFormatError(ValueError):
    """A time field is not one of the accepted explicit formats."""


def parse_aware_iso(value: object, *, field: str = "time") -> int:
    """Parse an offset-aware ISO timestamp to absolute minutes.

    Seconds are floored to the minute.  Official timestamps are still echoed
    separately by the caller; this value is only for integer-minute arithmetic.
    """
    if not isinstance(value, str) or not value.strip():
        raise TimeFormatError(f"{field} 必须是带偏移的 ISO 时间")
    text = value.strip()
    if _DATE_RE.fullmatch(text):
        raise TimeFormatError(f"{field} 只有日期，不能作为明确时刻")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise TimeFormatError(f"{field} 不是合法 ISO 时间") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise TimeFormatError(f"{field} 必须带时区偏移")
    return int(parsed.astimezone(TZ).timestamp() // 60)


def parse_local_date(value: object, *, field: str = "date") -> date:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value.strip()):
        raise TimeFormatError(f"{field} 必须是 YYYY-MM-DD")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise TimeFormatError(f"{field} 不是有效日期") from exc


def parse_clock(value: object, *, field: str = "time") -> int:
    """Parse strict HH:MM to minutes after local midnight."""
    if not isinstance(value, str) or not _CLOCK_RE.fullmatch(value.strip()):
        raise TimeFormatError(f"{field} 必须是 HH:MM")
    hh, mm = value.strip().split(":")
    return int(hh) * 60 + int(mm)


def clock_text(minutes: int) -> str:
    minutes %= 1440
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def local_day_start(day: date) -> int:
    return int(datetime.combine(day, time.min, tzinfo=TZ).timestamp() // 60)


def local_minute(day: date, clock: int) -> int:
    return local_day_start(day) + clock


def next_midnight(minute: int) -> int:
    return local_day_start(local_date(minute) + timedelta(days=1))


def local_date(minute: int) -> date:
    return datetime.fromtimestamp(minute * 60, TZ).date()


def local_clock_text(minute: int) -> str:
    dt = datetime.fromtimestamp(minute * 60, TZ)
    return f"{dt.hour:02d}:{dt.minute:02d}"


def iso_text(minute: int) -> str:
    return datetime.fromtimestamp(minute * 60, TZ).isoformat(timespec="seconds")


def short_clock_iso(day: date, minutes_after_midnight: int) -> str:
    return iso_text(local_day_start(day) + minutes_after_midnight)


def weekday_label(day: date) -> str:
    return WEEKDAYS[day.weekday()]


def ceil_grid(minute: int, grid: int) -> int:
    return -((-minute) // grid) * grid


def floor_grid(minute: int, grid: int) -> int:
    return (minute // grid) * grid


def ceil_to_minute(minute: int) -> int:
    return minute


def overlaps(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    """Half-open interval overlap."""
    return a_start < b_end and b_start < a_end


def overlap_minutes(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    return max(0, min(a_end, b_end) - max(a_start, b_start))


def window_bounds(day_text: str, start_text: str, end_text: str) -> tuple[int, int]:
    """Convert a date + HH:MM pair to an absolute-minute half-open interval.

    An end at or before its start means the window crosses local midnight.
    Equal times (an empty or ambiguous 24-hour notation) are rejected by the
    caller before this helper is used for availability.
    """
    day = parse_local_date(day_text, field="available.date")
    start_minute = parse_clock(start_text, field="available.start")
    end_minute = parse_clock(end_text, field="available.end")
    start = local_minute(day, start_minute)
    end = local_minute(day, end_minute)
    if end <= start:
        end += 1440
    return start, end


def time_from_local_iso(value: str) -> tuple[date, int]:
    """Return (local date, minute of day) for an aware ISO timestamp."""
    absolute = parse_aware_iso(value)
    dt = datetime.fromtimestamp(absolute * 60, TZ)
    return dt.date(), dt.hour * 60 + dt.minute
