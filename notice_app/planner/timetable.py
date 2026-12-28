"""Manual weekly timetable, odd/even weeks, exam weeks and date exceptions.

All generated occurrences are virtual temporary busy blocks for preview only.
They are never written into Store or the formal calendar.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from .input import ValidationError
from . import timeutil as tm


def _as_weekday(value: Any, field: str) -> int:
    if isinstance(value, str) and value in tm.WEEKDAYS:
        return tm.WEEKDAYS.index(value) + 1
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 7:
        raise ValueError(f"{field} 必须是 1（周一）–7（周日）")
    return value


def _str_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"{field} 必须是字符串数组")
    seen: list[str] = []
    for item in value:
        text = item.strip()
        if text and text not in seen:
            seen.append(text)
    return seen


def expand_timetable(raw: dict[str, Any], *, now: int, days: int = 7) -> dict[str, Any]:
    errors: list[dict[str, str]] = []
    warnings: list[str] = []
    today = tm.local_date(now)
    horizon_end = tm.local_day_start(today + timedelta(days=days))

    raw_rules = raw.get("weekly_classes")
    if raw_rules is None:
        raw_rules = raw.get("weekly_rules", [])
    if not isinstance(raw_rules, list):
        raise ValidationError(
            [{"field": "weekly_classes", "code": "type", "message": "weekly_classes 必须是数组"}]
        )
    raw_exceptions = raw.get("timetable_exceptions", [])
    if raw_exceptions is None:
        raw_exceptions = []
    if not isinstance(raw_exceptions, list):
        raise ValidationError(
            [{"field": "timetable_exceptions", "code": "type", "message": "timetable_exceptions 必须是数组"}]
        )
    raw_exam = raw.get("exam_weeks", [])
    if raw_exam is None:
        raw_exam = []
    if not isinstance(raw_exam, list):
        raise ValidationError(
            [{"field": "exam_weeks", "code": "type", "message": "exam_weeks 必须是日期数组"}]
        )

    term_start_raw = raw.get("term_start")
    term_start: date | None = None
    if term_start_raw not in (None, ""):
        try:
            term_start = tm.parse_local_date(term_start_raw, field="term_start")
        except ValueError as exc:
            errors.append({"field": "term_start", "code": "date", "message": str(exc)})

    exam_mondays: set[date] = set()
    exam_dates: list[date] = []
    for index, item in enumerate(raw_exam):
        try:
            day = tm.parse_local_date(item, field=f"exam_weeks[{index}]")
        except ValueError as exc:
            errors.append({"field": f"exam_weeks[{index}]", "code": "date", "message": str(exc)})
            continue
        exam_mondays.add(day - timedelta(days=day.weekday()))
        exam_dates.append(day)

    rules: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(raw_rules):
        field = f"weekly_classes[{index}]"
        if not isinstance(item, dict):
            errors.append({"field": field, "code": "type", "message": "课表规则必须是对象"})
            continue
        rule_id = str(item.get("id") or f"rule-{index + 1}").strip()
        if not rule_id or len(rule_id) > 100:
            errors.append({"field": f"{field}.id", "code": "value", "message": "课表规则需要有效 id"})
            continue
        if rule_id in rules:
            errors.append({"field": f"{field}.id", "code": "duplicate", "message": f"课表规则 id 重复：{rule_id}"})
            continue
        rule: dict[str, Any] = {"id": rule_id, "index": index}
        try:
            rule["title"] = str(item.get("title") or "固定课表").strip() or "固定课表"
            rule["weekday"] = _as_weekday(item.get("weekday"), f"{field}.weekday")
            rule["start_clock"] = tm.parse_clock(item.get("start"), field=f"{field}.start")
            rule["end_clock"] = tm.parse_clock(item.get("end"), field=f"{field}.end")
            if rule["start_clock"] == rule["end_clock"]:
                raise ValueError("课表起止时间不能相同")
            weeks = str(item.get("weeks") or "all").lower()
            if weeks not in {"all", "odd", "even"}:
                raise ValueError(f"{field}.weeks 只能是 all / odd / even")
            rule["weeks"] = weeks
            week_list = item.get("week_list")
            if week_list in (None, []):
                rule["week_list"] = None
            else:
                if not isinstance(week_list, list):
                    raise ValueError(f"{field}.week_list 必须是周次整数数组")
                cleaned_weeks: set[int] = set()
                for value in week_list:
                    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 60:
                        raise ValueError(f"{field}.week_list 只能包含 1–60 的整数")
                    cleaned_weeks.add(value)
                rule["week_list"] = sorted(cleaned_weeks) or None
            for key in ("week_start", "week_end"):
                value = item.get(key)
                if value not in (None, ""):
                    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 60:
                        raise ValueError(f"{field}.{key} 必须是 1–60 的整数")
                    rule[key] = value
                else:
                    rule[key] = None
            for key in ("start_date", "end_date"):
                value = item.get(key)
                rule[key] = (
                    tm.parse_local_date(value, field=f"{field}.{key}") if value not in (None, "") else None
                )
            if rule["week_start"] and rule["week_end"] and rule["week_start"] > rule["week_end"]:
                raise ValueError(f"{field}.week_start 不能晚于 week_end")
            rule["skip_exam_weeks"] = bool(item.get("skip_exam_weeks", False))
            rule["location"] = str(item.get("location") or "").strip() or None
            rule["resources"] = _str_list(item.get("resources"), f"{field}.resources")
            if (
                rule["weeks"] != "all"
                or rule["week_start"] is not None
                or rule["week_end"] is not None
                or rule["week_list"] is not None
            ):
                if term_start is None:
                    raise ValueError("使用单双周/周次范围时必须填写 term_start（学期第 1 周起始日）")
        except (ValueError, TypeError) as exc:
            errors.append({"field": field, "code": "value", "message": str(exc)})
            continue
        rules[rule_id] = rule

    # Build base occurrences.
    base_occurrences: dict[tuple[str, str], dict[str, Any]] = {}
    for rule in rules.values():
        cursor = today
        while cursor < tm.local_date(horizon_end):
            if cursor.weekday() + 1 != rule["weekday"]:
                cursor += timedelta(days=1)
                continue
            if rule["start_date"] and cursor < rule["start_date"]:
                cursor += timedelta(days=1)
                continue
            if rule["end_date"] and cursor > rule["end_date"]:
                cursor += timedelta(days=1)
                continue
            if rule["skip_exam_weeks"] and cursor - timedelta(days=cursor.weekday()) in exam_mondays:
                cursor += timedelta(days=1)
                continue
            week_no: int | None = None
            has_week_limits = (
                rule["weeks"] != "all"
                or rule["week_start"] is not None
                or rule["week_end"] is not None
                or rule["week_list"] is not None
            )
            if has_week_limits:
                assert term_start is not None
                delta_days = (cursor - term_start).days
                if delta_days < 0:
                    cursor += timedelta(days=1)
                    continue
                week_no = delta_days // 7 + 1
                if rule["weeks"] == "odd" and week_no % 2 == 0:
                    cursor += timedelta(days=1)
                    continue
                if rule["weeks"] == "even" and week_no % 2 == 1:
                    cursor += timedelta(days=1)
                    continue
                if rule["week_start"] is not None and week_no < rule["week_start"]:
                    cursor += timedelta(days=1)
                    continue
                if rule["week_end"] is not None and week_no > rule["week_end"]:
                    cursor += timedelta(days=1)
                    continue
                if rule["week_list"] is not None and week_no not in rule["week_list"]:
                    cursor += timedelta(days=1)
                    continue
            start = tm.local_minute(cursor, rule["start_clock"])
            end = tm.local_minute(cursor, rule["end_clock"])
            if end <= start:
                end += 1440
            base_occurrences[(rule["id"], cursor.isoformat())] = {
                "rule_id": rule["id"],
                "date": cursor,
                "title": rule["title"],
                "start": start,
                "end": end,
                "location": rule["location"],
                "resources": list(rule["resources"]),
                "week": week_no,
            }
            cursor += timedelta(days=1)

    cancelled: set[tuple[str, str]] = set()
    overrides: dict[tuple[str, str], dict[str, Any]] = {}
    adds: list[dict[str, Any]] = []
    for index, item in enumerate(raw_exceptions):
        field = f"timetable_exceptions[{index}]"
        if not isinstance(item, dict):
            errors.append({"field": field, "code": "type", "message": "课表例外必须是对象"})
            continue
        kind = str(item.get("kind") or item.get("action") or "").lower()
        if kind not in {"cancel", "override", "add"}:
            errors.append({"field": f"{field}.kind", "code": "enum", "message": "例外类型只能是 cancel / override / add"})
            continue
        try:
            day = tm.parse_local_date(item.get("date"), field=f"{field}.date")
        except ValueError as exc:
            errors.append({"field": f"{field}.date", "code": "date", "message": str(exc)})
            continue
        key = (str(item.get("rule_id") or ""), day.isoformat())
        in_window = tm.local_day_start(today) <= tm.local_day_start(day) < horizon_end
        if kind in {"cancel", "override"}:
            if key[0] not in rules:
                errors.append({"field": f"{field}.rule_id", "code": "unknown", "message": "例外引用了不存在的课表规则"})
                continue
            if key not in base_occurrences or not in_window:
                warnings.append(f"例外 {field} 没有匹配到七天内的课表发生时间，未生效")
                continue
            if kind == "cancel":
                cancelled.add(key)
                continue
            change: dict[str, Any] = {}
            if item.get("start") not in (None, "") or item.get("end") not in (None, ""):
                if item.get("start") in (None, "") or item.get("end") in (None, ""):
                    raise_error = "改时例外必须同时填写开始和结束时间"
                    errors.append({"field": field, "code": "value", "message": raise_error})
                    continue
                try:
                    change["start_clock"] = tm.parse_clock(item.get("start"), field=f"{field}.start")
                    change["end_clock"] = tm.parse_clock(item.get("end"), field=f"{field}.end")
                    if change["start_clock"] == change["end_clock"]:
                        raise ValueError("改时例外的开始和结束不能相同")
                except ValueError as exc:
                    errors.append({"field": field, "code": "time", "message": str(exc)})
                    continue
            if item.get("title") not in (None, ""):
                change["title"] = str(item["title"]).strip()
            if "location" in item:
                change["location"] = str(item.get("location") or "").strip() or None
            if "resources" in item:
                try:
                    change["resources"] = _str_list(item.get("resources"), f"{field}.resources")
                except ValueError as exc:
                    errors.append({"field": f"{field}.resources", "code": "value", "message": str(exc)})
                    continue
            if not change:
                warnings.append(f"例外 {field} 没有提供任何改动，未生效")
                continue
            overrides[key] = change
        else:  # add
            if not in_window:
                warnings.append(f"补课例外 {field} 不在七天内，未纳入")
                continue
            try:
                start_clock = tm.parse_clock(item.get("start"), field=f"{field}.start")
                end_clock = tm.parse_clock(item.get("end"), field=f"{field}.end")
                if start_clock == end_clock:
                    raise ValueError("补课起止时间不能相同")
                title = str(item.get("title") or "调休补课").strip() or "调休补课"
                location = str(item.get("location") or "").strip() or None
                resources = _str_list(item.get("resources"), f"{field}.resources")
            except ValueError as exc:
                errors.append({"field": field, "code": "value", "message": str(exc)})
                continue
            start = tm.local_minute(day, start_clock)
            end = tm.local_minute(day, end_clock)
            if end <= start:
                end += 1440
            adds.append(
                {
                    "id": str(item.get("id") or f"exception-{index + 1}"),
                    "title": title,
                    "start": start,
                    "end": end,
                    "location": location,
                    "resources": resources,
                    "date": day,
                }
            )

    if errors:
        raise ValidationError(errors)

    busy: list[dict[str, Any]] = []
    for key, occurrence in sorted(base_occurrences.items(), key=lambda pair: (pair[1]["start"], pair[0])):
        if key in cancelled:
            continue
        merged = dict(occurrence)
        change = overrides.get(key)
        if change:
            if "start_clock" in change:
                start = tm.local_minute(occurrence["date"], change["start_clock"])
                end = tm.local_minute(occurrence["date"], change["end_clock"])
                if end <= start:
                    end += 1440
                merged["start"], merged["end"] = start, end
            if "title" in change:
                merged["title"] = change["title"]
            if "location" in change:
                merged["location"] = change["location"]
            if "resources" in change:
                merged["resources"] = list(change["resources"])
        busy.append(
            {
                "id": f"timetable:{merged['rule_id']}:{merged['date'].isoformat()}",
                "title": merged["title"],
                "start": tm.iso_text(merged["start"]),
                "end": tm.iso_text(merged["end"]),
                "kind": "course",
                "location": merged.get("location"),
                "resources": list(merged.get("resources") or []),
                "source_refs": [
                    {"kind": "timetable", "rule_id": merged["rule_id"], "date": merged["date"].isoformat()}
                ],
            }
        )
    for add in adds:
        busy.append(
            {
                "id": f"timetable-exception:{add['id']}",
                "title": add["title"],
                "start": tm.iso_text(add["start"]),
                "end": tm.iso_text(add["end"]),
                "kind": "timetable_exception",
                "location": add.get("location"),
                "resources": list(add.get("resources") or []),
                "source_refs": [{"kind": "timetable_exception", "id": add["id"]}],
            }
        )
    busy.sort(key=lambda item: (item["start"], item["id"]))
    return {
        "busy": busy,
        "report": {
            "rules": len(rules),
            "occurrences": len(busy),
            "cancelled": len(cancelled),
            "overrides": len(overrides),
            "added": len(adds),
            "exam_week_dates": sorted(day.isoformat() for day in exam_dates),
            "warnings": warnings,
        },
    }
