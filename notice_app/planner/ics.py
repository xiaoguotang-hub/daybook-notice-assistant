"""Small, local, read-only ICS preview parser (Python standard library only).

Supported: unfolded VEVENTs, UID, SUMMARY, LOCATION, DTSTART/DTEND, DURATION,
STATUS:CANCELLED, EXDATE, RECURRENCE-ID overrides/cancellations, and a
restricted RRULE subset (DAILY/WEEKLY with INTERVAL/COUNT/UNTIL/BYDAY).

TZID handling is explicit: Asia/Shanghai aliases/UTC-style aliases are
converted; unknown TZIDs and unsupported recurrence rules are reported in
``unsupported`` for manual review rather than guessed.
"""
from __future__ import annotations

import re
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import timeutil as tm

_TEXT_ESCAPES = {"n": "\n", "N": "\n", ",": ",", ";": ";", "\\": "\\"}
_WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_WEEKDAY_ORDER = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
_SH_TZIDS = {
    "Asia/Shanghai",
    "PRC",
    "Asia/Chongqing",
    "Asia/Harbin",
    "China Standard Time",
}
_UTC_TZIDS = {"UTC", "Etc/UTC", "GMT", "Z", "Coordinated Universal Time"}


def _unescape_text(value: str) -> str:
    out: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            nxt = value[index + 1]
            out.append(_TEXT_ESCAPES.get(nxt, nxt))
            index += 2
        else:
            out.append(char)
            index += 1
    return "".join(out)


def _unfold(text: str) -> list[str]:
    physical = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines: list[str] = []
    for line in physical:
        if line.startswith((" ", "\t")) and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def _property(line: str) -> tuple[str, dict[str, str], str] | None:
    # Values may contain colons (URLs); split at the first unquoted colon.
    colon = -1
    in_quotes = False
    for index, char in enumerate(line):
        if char == '"':
            in_quotes = not in_quotes
        elif char == ":" and not in_quotes:
            colon = index
            break
    if colon < 0:
        return None
    left, value = line[:colon], line[colon + 1 :]
    parts = left.split(";")
    name = parts[0].upper()
    params: dict[str, str] = {}
    for token in parts[1:]:
        if "=" in token:
            key, val = token.split("=", 1)
            params[key.upper()] = val.strip('"')
    return name, params, value


def _parse_datetime(value: str, params: dict[str, str]) -> tuple[int | None, str | None]:
    """Return (absolute minute, error_reason)."""
    raw = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", raw):
        return None, "all_day"
    match = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z)?", raw)
    if not match:
        return None, "invalid_datetime"
    year, month, day, hour, minute, second, zulu = match.groups()
    try:
        naive = datetime(
            int(year), int(month), int(day), int(hour), int(minute), int(second)
        )
    except ValueError:
        return None, "invalid_datetime"
    tzid = params.get("TZID")
    if zulu:
        zone = timezone.utc
    elif tzid:
        if tzid in _SH_TZIDS:
            zone = tm.TZ
        elif tzid in _UTC_TZIDS:
            zone = timezone.utc
        else:
            return None, "unsupported_tzid"
    else:
        # Floating time in this local-only app is interpreted in the fixed
        # Asia/Shanghai calendar and explicitly labelled as such in warnings.
        zone = tm.TZ
    aware = naive.replace(tzinfo=zone).astimezone(tm.TZ)
    if aware.second:
        # Keep integer-minute arithmetic conservative (ceil to next minute).
        aware = aware.replace(second=0)
        return int(aware.timestamp() // 60) + 1, None
    return int(aware.timestamp() // 60), None


def _parse_until(value: str, params: dict[str, str]) -> tuple[int | None, str | None]:
    raw = value.strip()
    if re.fullmatch(r"\d{8}", raw):
        try:
            day = date(int(raw[0:4]), int(raw[4:6]), int(raw[6:8]))
        except ValueError:
            return None, "invalid_rrule"
        return tm.local_minute(day, 23 * 60 + 59), None
    return _parse_datetime(raw, params)


def _parse_duration(value: str) -> int | None:
    match = re.fullmatch(
        r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?",
        value.strip(),
    )
    if not match:
        return None
    sign, weeks, days, hours, minutes, seconds = match.groups()
    if sign == "-" or (seconds and int(seconds) != 0):
        return None
    total = 0
    if weeks:
        total += int(weeks) * 7 * 1440
    if days:
        total += int(days) * 1440
    if hours:
        total += int(hours) * 60
    if minutes:
        total += int(minutes)
    return total or None


def _parse_rrule(value: str) -> tuple[dict[str, Any] | None, str | None]:
    tokens: dict[str, str] = {}
    for part in value.strip().split(";"):
        if not part:
            continue
        if "=" not in part:
            return None, "unsupported_rrule"
        key, val = part.split("=", 1)
        tokens[key.upper()] = val
    allowed = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "WKST"}
    if set(tokens) - allowed:
        return None, "unsupported_rrule"
    freq = tokens.get("FREQ", "").upper()
    if freq not in {"DAILY", "WEEKLY"}:
        return None, "unsupported_rrule"
    try:
        interval = int(tokens.get("INTERVAL", "1"))
    except ValueError:
        return None, "unsupported_rrule"
    if interval < 1 or interval > 366:
        return None, "unsupported_rrule"
    count: int | None = None
    if "COUNT" in tokens:
        try:
            count = int(tokens["COUNT"])
        except ValueError:
            return None, "unsupported_rrule"
        if count <= 0 or count > 10_000:
            return None, "unsupported_rrule"
    if "WKST" in tokens and tokens["WKST"].upper() != "MO":
        return None, "unsupported_rrule"
    byday: list[int] | None = None
    if "BYDAY" in tokens:
        if freq != "WEEKLY":
            return None, "unsupported_rrule"
        codes = [item.strip().upper() for item in tokens["BYDAY"].split(",") if item.strip()]
        if not codes or any(code not in _WEEKDAYS for code in codes):
            return None, "unsupported_rrule"
        byday = sorted({_WEEKDAYS[code] for code in codes})
    until: int | None = None
    if "UNTIL" in tokens:
        until, error = _parse_until(tokens["UNTIL"], {})
        if error or until is None:
            return None, "unsupported_rrule"
    return {
        "freq": freq,
        "interval": interval,
        "count": count,
        "until": until,
        "byday": byday,
    }, None


def _rrule_occurrences(
    start: int,
    duration: int,
    rule: dict[str, Any],
    window_start: int,
    window_end: int,
) -> tuple[list[int], bool]:
    """Return candidate occurrence starts; bool indicates guard exhaustion."""
    occurrences: list[int] = []
    emitted = 0
    first_day = tm.local_date(start)
    start_clock = start - tm.local_day_start(first_day)
    count = rule.get("count")
    until = rule.get("until")
    interval = int(rule["interval"])
    guard = 0
    if rule["freq"] == "DAILY":
        cursor = start
        while cursor < window_end + 1:
            guard += 1
            if guard > 50_000:
                return occurrences, True
            if until is not None and cursor > until:
                break
            if count is not None and emitted >= count:
                break
            if count is not None or cursor >= start:
                emitted += 1
            if cursor + duration > window_start and cursor < window_end:
                occurrences.append(cursor)
            if cursor >= window_end and (count is None or emitted >= count):
                break
            cursor += interval * 1440
        return occurrences, False

    # WEEKLY, anchored at the Monday of DTSTART's local week.
    byday = rule.get("byday") or [first_day.weekday()]
    week_monday = first_day - timedelta(days=first_day.weekday())
    week_index = 0
    while True:
        guard += 1
        if guard > 30_000:
            return occurrences, True
        monday = week_monday + timedelta(days=7 * interval * week_index)
        any_in_future = False
        for weekday in byday:
            candidate = tm.local_minute(monday + timedelta(days=weekday), start_clock)
            if candidate < start:
                continue
            if until is not None and candidate > until:
                continue
            if count is not None and emitted >= count:
                break
            emitted += 1
            if candidate + duration > window_start and candidate < window_end:
                occurrences.append(candidate)
            if candidate < window_end:
                any_in_future = True
            if candidate >= window_end:
                break
        if count is not None and emitted >= count:
            break
        if monday > tm.local_date(window_end) + timedelta(days=8):
            break
        if not any_in_future and monday > first_day + timedelta(days=14) and until is None and count is None:
            break
        week_index += 1
        if week_index > 20_000:
            return occurrences, True
    return sorted(set(occurrences)), False


_REASONS = {
    "all_day": "全天/只有日期的日程未导入（不把它当成一个明确时刻）",
    "invalid_datetime": "DTSTART/DTEND 时间格式无法识别",
    "unsupported_tzid": "TZID 不是已支持的上海/UTC 别名，未猜测时区",
    "missing_uid": "VEVENT 缺少 UID，无法按 UID 与发生时间去重",
    "missing_end": "VEVENT 缺少 DTEND/DURATION，无法确定时长",
    "invalid_time": "VEVENT 的结束时间不晚于开始时间",
    "unsupported_rrule": "RRULE 含未支持的规则（当前只支持 DAILY/WEEKLY 的常用子集）",
    "recurrence_too_large": "重复规则展开超过本地预览保护上限，未继续猜测",
    "invalid_duration": "DURATION 无法识别或不是整分钟",
}


def _unsupported(uid: str, title: str, reason: str, detail: str = "") -> dict[str, Any]:
    return {
        "uid": uid,
        "title": title,
        "reason": reason,
        "message": _REASONS.get(reason, reason),
        "detail": detail,
    }


def _event_record(lines: list[str], index: int) -> dict[str, Any]:
    record: dict[str, Any] = {"index": index, "properties": {}}
    for line in lines:
        prop = _property(line)
        if prop is None:
            continue
        name, params, value = prop
        if name == "EXDATE":
            record["properties"].setdefault("EXDATE", []).append((params, value))
        elif name == "RRULE":
            record["properties"].setdefault("RRULE", []).append((params, value))
        else:
            record["properties"].setdefault(name, []).append((params, value))
    return record


def parse_ics(text: str, *, window_start: int, window_end: int) -> dict[str, Any]:
    """Parse local ICS text; never raises for unsupported content (reports it)."""
    unsupported: list[dict[str, Any]] = []
    warnings: list[str] = []
    duplicates_removed = 0
    cancelled_occurrences = 0
    events_by_uid: "OrderedDict[str, list[dict[str, Any]]]" = OrderedDict()
    if not isinstance(text, str) or not text.strip():
        return {
            "events": [],
            "unsupported": [],
            "warnings": ["没有 ICS 文本"],
            "duplicates_removed": 0,
            "cancelled_occurrences": 0,
            "counts": {"vevents": 0, "occurrences_in_window": 0, "unsupported": 0, "duplicates_removed": 0},
        }
    lines = _unfold(text)
    raw_events: list[list[str]] = []
    current: list[str] | None = None
    for line in lines:
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            current = []
        elif upper == "END:VEVENT":
            if current is not None:
                raw_events.append(current)
            current = None
        elif current is not None:
            current.append(line)
    if current is not None:
        warnings.append("ICS 中存在未闭合的 VEVENT，已忽略该段")

    for index, event_lines in enumerate(raw_events):
        rec = _event_record(event_lines, index)
        props = rec["properties"]

        def one(name: str) -> str:
            values = props.get(name) or []
            return values[0][1].strip() if values else ""

        uid = one("UID")
        summary = _unescape_text(one("SUMMARY")) or "未命名日程"
        location = _unescape_text(one("LOCATION"))
        if not uid:
            unsupported.append(_unsupported("", summary, "missing_uid", f"VEVENT #{index + 1}"))
            continue
        status = one("STATUS").upper()
        # Parse DTSTART/DTEND/DURATION.
        dt_prop = (props.get("DTSTART") or [None])[0]
        if not dt_prop:
            unsupported.append(_unsupported(uid, summary, "invalid_datetime", "缺少 DTSTART"))
            continue
        start, error = _parse_datetime(dt_prop[1], dt_prop[0])
        if error or start is None:
            unsupported.append(_unsupported(uid, summary, error or "invalid_datetime", "DTSTART=" + dt_prop[1]))
            continue
        end: int | None = None
        end_prop = (props.get("DTEND") or [None])[0]
        if end_prop:
            end, end_error = _parse_datetime(end_prop[1], end_prop[0])
            if end_error or end is None:
                unsupported.append(_unsupported(uid, summary, end_error or "invalid_datetime", "DTEND=" + end_prop[1]))
                continue
        elif props.get("DURATION"):
            duration_value = _parse_duration(props["DURATION"][0][1])
            if duration_value is None:
                unsupported.append(_unsupported(uid, summary, "invalid_duration", props["DURATION"][0][1]))
                continue
            end = start + duration_value
        if end is None:
            unsupported.append(_unsupported(uid, summary, "missing_end"))
            continue
        if end <= start:
            unsupported.append(_unsupported(uid, summary, "invalid_time"))
            continue

        exdates: set[int] = set()
        exdate_error = False
        for params, value in props.get("EXDATE", []):
            for item in value.split(","):
                item = item.strip()
                if not item:
                    continue
                parsed, err = _parse_datetime(item, params)
                if err or parsed is None:
                    unsupported.append(_unsupported(uid, summary, err or "invalid_datetime", "EXDATE=" + item))
                    exdate_error = True
                else:
                    exdates.add(parsed)
        if exdate_error:
            continue
        rrule_raw = props.get("RRULE") or []
        if len(rrule_raw) > 1:
            unsupported.append(_unsupported(uid, summary, "unsupported_rrule", "同一 VEVENT 含多个 RRULE"))
            continue
        rrule: dict[str, Any] | None = None
        if rrule_raw:
            rrule, rule_error = _parse_rrule(rrule_raw[0][1])
            if rule_error or rrule is None:
                unsupported.append(_unsupported(uid, summary, rule_error or "unsupported_rrule", rrule_raw[0][1]))
                continue
        recurrence_id: int | None = None
        rid_prop = (props.get("RECURRENCE-ID") or [None])[0]
        if rid_prop:
            recurrence_id, rid_error = _parse_datetime(rid_prop[1], rid_prop[0])
            if rid_error or recurrence_id is None:
                unsupported.append(_unsupported(uid, summary, rid_error or "invalid_datetime", "RECURRENCE-ID=" + rid_prop[1]))
                continue
        parsed_event = {
            "index": index,
            "uid": uid,
            "summary": summary,
            "location": location,
            "start": start,
            "end": end,
            "duration": end - start,
            "rrule": rrule,
            "exdates": exdates,
            "recurrence_id": recurrence_id,
            "status": status,
        }
        events_by_uid.setdefault(uid, []).append(parsed_event)

    result_by_key: dict[tuple[str, int], dict[str, Any]] = {}

    def add_event(uid: str, title: str, location: str, start: int, end: int) -> None:
        nonlocal duplicates_removed
        if not (start < window_end and end > window_start):
            return
        key = (uid, start)
        if key in result_by_key:
            duplicates_removed += 1
            return
        result_by_key[key] = {
            "uid": uid,
            "occurrence_id": f"{uid}:{start}",
            "title": title,
            "location": location or None,
            "start": tm.iso_text(start),
            "end": tm.iso_text(end),
            "start_minute": start,
            "end_minute": end,
        }

    unsupported_uids = {item["uid"] for item in unsupported if item.get("uid")}
    for uid, group in events_by_uid.items():
        if uid in unsupported_uids:
            # A bad EXDATE/RRULE/TZID in this series makes its full occurrence
            # set unreliable; report it for manual review and import nothing.
            continue
        masters = [item for item in group if item["recurrence_id"] is None]
        overrides = [item for item in group if item["recurrence_id"] is not None]
        override_times = {item["recurrence_id"] for item in overrides}
        unsupported_uid = False
        for master in masters:
            if master["status"] == "CANCELLED":
                cancelled_occurrences += 1
                continue
            starts: list[int]
            guard_hit = False
            if master["rrule"] is not None:
                starts, guard_hit = _rrule_occurrences(
                    master["start"], master["duration"], master["rrule"], window_start, window_end
                )
                if guard_hit:
                    unsupported.append(
                        _unsupported(uid, master["summary"], "recurrence_too_large", "RRULE 展开超过保护上限")
                    )
                    unsupported_uid = True
            else:
                starts = [master["start"]]
                if master["start"] + master["duration"] <= window_start or master["start"] >= window_end:
                    starts = []
            for occurrence in starts:
                if occurrence in master["exdates"]:
                    cancelled_occurrences += 1
                    continue
                if occurrence in override_times:
                    # A RECURRENCE-ID override/cancellation replaces the master occurrence.
                    continue
                end = occurrence + master["duration"]
                add_event(uid, master["summary"], master["location"], occurrence, end)
        if unsupported_uid:
            # Do not silently import overrides for a series whose expansion was
            # not fully understood.
            continue
        for override in overrides:
            if override["status"] == "CANCELLED":
                cancelled_occurrences += 1
                continue
            add_event(
                uid,
                override["summary"],
                override["location"],
                override["start"],
                override["end"],
            )

    events = sorted(result_by_key.values(), key=lambda item: (item["start_minute"], item["uid"]))
    # Public event objects use ISO strings; integer keys are useful internally.
    public_events = []
    for item in events:
        public_events.append(
            {
                "uid": item["uid"],
                "occurrence_id": item["occurrence_id"],
                "title": item["title"],
                "location": item["location"],
                "start": item["start"],
                "end": item["end"],
            }
        )
    return {
        "events": public_events,
        "unsupported": unsupported,
        "warnings": warnings + (["未带 TZID/UTC 的浮动时间按 Asia/Shanghai 解释"] if raw_events else []),
        "duplicates_removed": duplicates_removed,
        "cancelled_occurrences": cancelled_occurrences,
        "counts": {
            "vevents": len(raw_events),
            "occurrences_in_window": len(public_events),
            "unsupported": len(unsupported),
            "duplicates_removed": duplicates_removed,
        },
    }
