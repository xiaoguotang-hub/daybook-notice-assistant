"""Recurring-task rules, labels and next-occurrence arithmetic.

The public rule shape stored on a task is a small JSON object, e.g.
``{"freq":"weekly","weekday":3,"time":"20:00","precision":"datetime","raw":"每周三 20:00"}``.
``weekday`` is ISO-style: 1=Monday ... 7=Sunday (China, UTC+8).
"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Any

SH = timezone(timedelta(hours=8))
FREQUENCIES = {"daily", "weekly", "monthly"}
WEEKDAY_NAMES = ["一", "二", "三", "四", "五", "六", "日"]
_WEEKDAY_ALIASES = {
    "周一": 1, "周二": 2, "周三": 3, "周四": 4, "周五": 5, "周六": 6, "周日": 7, "周天": 7,
    "星期一": 1, "星期二": 2, "星期三": 3, "星期四": 4, "星期五": 5, "星期六": 6, "星期日": 7, "星期天": 7,
}


class RecurrenceEnded(ValueError):
    """The next occurrence would fall after the series' inclusive end date."""


_UNTIL_PREFIX = r"(?:到|至|截止|截至|结束)(?:日期|时间)?(?:为|是|于|在|[:：])?\s*"
_UNTIL_FULL_RE = re.compile(
    _UNTIL_PREFIX + r"(\d{4})\s*(?:年|[./-])\s*(\d{1,2})\s*(?:月|[./-])\s*(\d{1,2})\s*[日号]?"
)
_UNTIL_MONTH_DAY_RE = re.compile(
    _UNTIL_PREFIX + r"(\d{1,2})\s*(?:月|[./])\s*(\d{1,2})\s*[日号]?"
)
_UNTIL_EXPLICIT_KEYS = ("until_date", "end_date", "until", "ends_on")


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        return int(match.group()) if match else None
    return None


def _clock(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*(\d{1,2})\s*[:：]\s*(\d{2})(?:\s*:\s*\d{2})?\s*", value)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def _iso_date(value: Any) -> str | None:
    """Return a canonical YYYY-MM-DD for an explicit end-date value."""

    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        return None
    match = re.match(r"^\s*(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*[日号]?", value)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat()
    except ValueError:
        return None


def _until_from_text(text: str) -> tuple[str | None, str | None]:
    """Read an inclusive end date from wording like ``到 1 月 5 日``."""

    if not text:
        return None, None
    match = _UNTIL_FULL_RE.search(text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat(), None
        except ValueError:
            pass
    match = _UNTIL_MONTH_DAY_RE.search(text)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        try:
            date(2000, month, day)  # accepts 2/29; the real year is resolved later
        except ValueError:
            pass
        else:
            return None, f"{month:02d}-{day:02d}"
    return None, None


def _resolve_month_day(month_day: str, base: date) -> date | None:
    try:
        month, day = (int(part) for part in str(month_day).split("-"))
    except (TypeError, ValueError):
        return None
    for offset in range(0, 5):
        try:
            candidate = date(base.year + offset, month, day)
        except ValueError:
            continue
        if candidate >= base:
            return candidate
    return None


def resolved_until_date(rule: dict[str, Any] | None, anchor: Any = None) -> date | None:
    """Return the inclusive last date of a rule, resolving a bare month/day.

    ``until_date`` is the canonical field.  Older/prompt-provided rules may
    only carry the original wording (for example ``到 1 月 5 日``); that is
    kept as ``until_month_day`` and resolved against the series start (or the
    anchor passed by the caller) so the year rolls over correctly.
    """

    norm = normalize_recurrence(rule)
    if norm is None or norm.get("until_disabled"):
        return None
    if norm.get("until_date"):
        try:
            return date.fromisoformat(norm["until_date"])
        except ValueError:
            return None
    month_day = norm.get("until_month_day")
    if not month_day:
        return None
    base: date | None = None
    if isinstance(anchor, datetime):
        base = (anchor.astimezone(SH) if anchor.tzinfo else anchor.replace(tzinfo=SH)).date()
    elif isinstance(anchor, date):
        base = anchor
    elif isinstance(anchor, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", anchor[:10]):
        try:
            base = date.fromisoformat(anchor[:10])
        except ValueError:
            base = None
    if base is None and norm.get("anchor_date"):
        try:
            base = date.fromisoformat(norm["anchor_date"])
        except ValueError:
            base = None
    return _resolve_month_day(month_day, base) if base is not None else None


def event_occurrence_cap(event: dict[str, Any] | None) -> dict[str, Any] | None:
    """Inclusive cap for preparation series linked to an event.

    Prep work may not outlive the event it prepares for.  A date-only event
    allows preparation on that day; a timed event only allows occurrences
    whose own time is not after the event start.
    """

    if not isinstance(event, dict):
        return None
    points: list[tuple[datetime, str]] = []
    for key in ("deadline", "event_start"):
        point = event.get(key)
        if not isinstance(point, dict) or not point.get("at"):
            continue
        try:
            dt = datetime.fromisoformat(str(point["at"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=SH)
        points.append((dt.astimezone(SH), str(point.get("precision") or "datetime")))
    if not points:
        return None
    at, precision = min(points, key=lambda pair: pair[0])
    return {"date": at.date(), "at": at, "date_only": precision == "date"}


def within_event_cap(day: date, at: datetime | None, cap: dict[str, Any] | None) -> bool:
    if not isinstance(cap, dict):
        return True
    limit = cap.get("date")
    if isinstance(limit, str):
        limit = date.fromisoformat(limit)
    if limit is None:
        return True
    if day > limit:
        return False
    if day < limit or at is None or cap.get("date_only"):
        return True
    cap_at = cap.get("at")
    if isinstance(cap_at, str):
        cap_at = datetime.fromisoformat(cap_at)
    if not isinstance(cap_at, datetime):
        return True
    if at.tzinfo is None:
        at = at.replace(tzinfo=SH)
    if cap_at.tzinfo is None:
        cap_at = cap_at.replace(tzinfo=SH)
    return at.astimezone(SH) <= cap_at.astimezone(SH)


def normalize_recurrence(raw: Any) -> dict[str, Any] | None:
    """Return a canonical recurrence dict, or None for absent/invalid input."""

    if raw is None or raw is False:
        return None
    if not isinstance(raw, dict):
        return None
    freq = str(raw.get("freq") or "").strip().lower()
    if freq not in FREQUENCIES:
        return None
    clock = _clock(raw.get("time"))
    rule: dict[str, Any] = {
        "freq": freq,
        "time": clock,
        "precision": "datetime" if clock else "date",
        "raw": str(raw.get("raw") or "").strip()[:120],
    }
    if freq == "weekly":
        weekday = raw.get("weekday")
        if isinstance(weekday, str) and weekday.strip() in _WEEKDAY_ALIASES:
            weekday = _WEEKDAY_ALIASES[weekday.strip()]
        weekday = _int(weekday)
        if weekday is None or not 1 <= weekday <= 7:
            return None
        rule["weekday"] = weekday
    elif freq == "monthly":
        day = _int(raw.get("day"))
        if day is None or not 1 <= day <= 31:
            return None
        rule["day"] = day
    if isinstance(raw.get("series_id"), str) and raw["series_id"].strip():
        rule["series_id"] = raw["series_id"].strip()
    # Deadline-free recurring tasks (notably preparation tasks) anchor their
    # occurrence on a date instead of a deadline/event_start timestamp.
    anchor = raw.get("anchor_date")
    if isinstance(anchor, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", anchor.strip()):
        try:
            rule["anchor_date"] = date.fromisoformat(anchor.strip()).isoformat()
        except ValueError:
            pass
    # Materialised daily occurrences are independent siblings: completing one
    # must never create or change another day's task.
    if raw.get("independent") is True:
        rule["independent"] = True
    # Series lifecycle flags.  They live in the recurrence JSON so every
    # occurrence (including the independent daily copies) agrees on them.
    if raw.get("paused") is True:
        rule["paused"] = True
    if raw.get("ended") is True:
        rule["ended"] = True
    if raw.get("until_disabled") is True:
        rule["until_disabled"] = True
    explicit_until = any(key in raw for key in _UNTIL_EXPLICIT_KEYS)
    if explicit_until:
        declared = None
        for key in _UNTIL_EXPLICIT_KEYS:
            if key in raw and raw.get(key) not in (None, ""):
                declared = _iso_date(raw.get(key))
                break
        if declared:
            rule["until_date"] = declared
        else:
            # An explicit empty value clears an end date that only existed in
            # the original wording; stop re-interpreting that wording.
            rule["until_disabled"] = True
    elif not rule.get("until_disabled"):
        full_date, month_day = _until_from_text(rule.get("raw") or "")
        if full_date:
            rule["until_date"] = full_date
        elif month_day:
            rule["until_month_day"] = month_day
    if (
        "until_date" not in rule
        and "until_disabled" not in rule
        and "until_month_day" in rule
        and "anchor_date" in rule
    ):
        try:
            resolved = _resolve_month_day(
                rule["until_month_day"], date.fromisoformat(rule["anchor_date"])
            )
        except ValueError:
            resolved = None
        if resolved is not None:
            rule["until_date"] = resolved.isoformat()
            rule.pop("until_month_day", None)
    if isinstance(raw.get("last_next_task_id"), str) and raw["last_next_task_id"].strip():
        rule["last_next_task_id"] = raw["last_next_task_id"].strip()
    return rule


def with_series(rule: dict[str, Any] | None, series_id: str) -> dict[str, Any] | None:
    if rule is None:
        return None
    return {**rule, "series_id": series_id}


def format_recurrence(rule: dict[str, Any] | None) -> str:
    if not isinstance(rule, dict):
        return ""
    freq = rule.get("freq")
    if freq == "daily":
        text = "每天"
    elif freq == "weekly":
        try:
            text = f"每周{WEEKDAY_NAMES[int(rule.get('weekday')) - 1]}"
        except (TypeError, ValueError, IndexError):
            text = "每周"
    elif freq == "monthly":
        text = f"每月{rule.get('day')}日"
    else:
        return ""
    if rule.get("time"):
        text += " " + str(rule["time"])
    if rule.get("until_date"):
        text += f"（到 {rule['until_date']} 止）"
    elif rule.get("until_month_day"):
        text += f"（到 {rule['until_month_day']} 止）"
    return text


def _at(day: Any, clock: str | None) -> datetime:
    if clock:
        hour, minute = (int(part) for part in clock.split(":"))
        return datetime(day.year, day.month, day.day, hour, minute, tzinfo=SH)
    return datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=SH)


def first_occurrence_date(rule: dict[str, Any], today: date) -> date:
    """First date on/after ``today`` that matches a deadline-free rule."""
    norm = normalize_recurrence(rule)
    if norm is None:
        raise ValueError("invalid recurrence rule")
    if norm["freq"] == "daily":
        return today
    if norm["freq"] == "weekly":
        return today + timedelta(days=(int(norm["weekday"]) - today.isoweekday()) % 7)
    # monthly: clamp to the month's last day, like next_occurrence() does.
    day = min(int(norm["day"]), calendar.monthrange(today.year, today.month)[1])
    if day >= today.day:
        return date(today.year, today.month, day)
    year, month = _next_month(today.year, today.month)
    day = min(int(norm["day"]), calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def next_occurrence(rule: dict[str, Any], anchor: datetime, now: datetime) -> datetime:
    """Return the next due occurrence strictly after ``anchor`` and ``now``.

    Raises :class:`RecurrenceEnded` (a ``ValueError``) when the series has an
    inclusive end date and the candidate would fall after it.
    """

    norm = normalize_recurrence(rule)
    if norm is None:
        raise ValueError("invalid recurrence rule")
    anchor = anchor.astimezone(SH)
    now = now.astimezone(SH)
    clock = norm["time"]
    until = resolved_until_date(norm, anchor)

    def bounded(candidate: datetime) -> datetime:
        if until is not None and candidate.date() > until:
            raise RecurrenceEnded("重复系列已到结束日期")
        return candidate

    if norm["freq"] == "weekly":
        candidate_day = anchor.date() + timedelta(
            days=(int(norm["weekday"]) - 1 - anchor.weekday()) % 7
        )
        candidate = _at(candidate_day, clock)
        if candidate <= anchor:
            candidate_day = candidate_day + timedelta(days=7)
            candidate = _at(candidate_day, clock)
        while candidate <= now:
            candidate_day = candidate_day + timedelta(days=7)
            candidate = _at(candidate_day, clock)
        return bounded(candidate)
    if norm["freq"] == "monthly":
        year, month = anchor.year, anchor.month
        day = min(int(norm["day"]), calendar.monthrange(year, month)[1])
        candidate = _at(datetime(year, month, day).date(), clock)
        if candidate <= anchor:
            year, month = _next_month(year, month)
        while True:
            day = min(int(norm["day"]), calendar.monthrange(year, month)[1])
            candidate = _at(datetime(year, month, day).date(), clock)
            if candidate > anchor and candidate > now:
                return bounded(candidate)
            year, month = _next_month(year, month)
    # daily
    candidate_day = anchor.date() + timedelta(days=1)
    candidate = _at(candidate_day, clock)
    while candidate <= now:
        candidate_day = candidate_day + timedelta(days=1)
        candidate = _at(candidate_day, clock)
    return bounded(candidate)


def advance_timepoint(point: dict[str, Any], rule: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    """Shift one stored timepoint by the recurrence rule."""

    at_raw = point.get("at") if isinstance(point, dict) else None
    if not at_raw:
        return None
    try:
        anchor = datetime.fromisoformat(str(at_raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=SH)
    upcoming = next_occurrence(rule, anchor, now)
    result = dict(point)
    result["at"] = upcoming.isoformat(timespec="seconds")
    result["precision"] = rule.get("precision", "datetime")
    if rule.get("raw"):
        result["raw"] = rule["raw"]
    return result
