"""Lightweight proactive insights: 7-day capacity forecast and habit hints."""
from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from notice_parser.tasks import normalize_for_match

from .event_prep import TEMPLATES as PREP_TEMPLATES
from .recurrence import SH

WEEKDAY_LABELS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
WEATHER_LABELS = ["晴", "多云", "小雨", "暴雨预警", "大暴雨预警"]

# The capacity card's minute reading is a coarse, explicitly labelled estimate.
# It is the same 8-hour reference budget for every day; it is NOT the user's
# confirmed availability (the planner's available windows live in the browser
# draft and never reach this server-side forecast).  The UI always prints the
# budget next to "剩余可用" and the API accepts a caller-supplied budget.
DEFAULT_DAY_BUDGET_MINUTES = 8 * 60


def _positive_minutes(value: Any) -> int | None:
    """Return a usable positive minute value, or None when it is unknown."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = int(value)
    return number if number > 0 else None


def _prep_estimate_minutes(task: dict[str, Any]) -> int | None:
    """The template estimate for an event-linked prep task (never a due date)."""
    prep = task.get("prep_for")
    if not isinstance(prep, dict):
        return None
    direct = _positive_minutes(prep.get("estimated_minutes"))
    if direct:
        return direct
    template = PREP_TEMPLATES.get(str(prep.get("template_id") or ""))
    return _positive_minutes(template.get("estimated_minutes")) if template else None


def _confirmed_fixed_minutes(task: dict[str, Any]) -> int | None:
    """Only an explicitly supplied activity duration may enter the minute total.

    Task snapshots normally carry just a start/due point; planner durations live
    in the browser draft and are not part of this payload.  A deadline is a
    due point, never a duration, so it is never converted into occupied minutes.
    """
    return _positive_minutes(task.get("duration_minutes"))


def _minute_level(minutes: int, budget: int) -> int:
    """Weather from known workload minutes: 25/50/75% of the reference day."""
    if minutes <= 0:
        return 0
    if budget <= 0:
        return 4
    if minutes * 4 <= budget:
        return 1
    if minutes * 2 <= budget:
        return 2
    if minutes * 4 <= budget * 3:
        return 3
    return 4


def _as_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SH)
    return parsed.astimezone(SH)


def _point_date(point: Any) -> date | None:
    if not isinstance(point, dict):
        return None
    parsed = _as_datetime(point.get("at"))
    return parsed.date() if parsed else None


def plan_details(task):
    """Derive the limit from the current official times even after a correction."""
    limits = [_as_datetime((task.get(k) or {}).get("at")) for k in ("deadline", "event_start")]
    # Linked preparation keeps no official deadline; ``prep_limit`` is the
    # internal arrangement bound (linked event start / own anchor day) that
    # snapshot.py attaches for manual plans, adopted segments and reminders.
    prep_limit = _as_datetime(task.get("prep_limit"))
    if prep_limit:
        limits.append(prep_limit)
    limit = min((dt for dt in limits if dt), default=None)
    plan = task.get("plan") or {}
    start = _as_datetime(plan.get("at"))
    minutes = plan.get("minutes") or 0
    latest = limit - timedelta(minutes=minutes) if limit and minutes else None
    # A task without an official deadline (notably an estimate-only prep task)
    # has nothing to conflict with.  With a deadline/event limit, keep the
    # original strict comparisons exactly.
    conflict = bool(limit and start and (start >= limit or (latest and start > latest)))
    study = plan.get("study",{})
    if study.get("scheduled"):
        event = task.get("event_start") or {}
        exam = _as_datetime(event.get("at"))
        if exam and event.get("precision") in ("date","day","date_only"):
            exam = exam.replace(hour=0,minute=0,second=0,microsecond=0)
        if exam:
            limit = min(exam,limit) if limit else exam
        latest = None
        conflict = bool(study["parts"]) and (not limit or not exam or any(
            _as_datetime(p["at"]) + timedelta(minutes=p["minutes"]) > limit for p in study["parts"]))
    if plan.get("segments"):
        conflict = bool(limit) and any(
            _as_datetime(p["at"]) + timedelta(minutes=p["minutes"]) > limit
            for p in plan["segments"] if not p.get("result")
        )
    return {"limit": limit.isoformat() if limit else None,
            "latest": latest.isoformat() if latest else None,
            "conflict": conflict}


def build_capacity(
    tasks: list[dict[str, Any]],
    now: datetime,
    *,
    start_offset: int = 0,
    day_budget_minutes: int = DEFAULT_DAY_BUDGET_MINUTES,
) -> list[dict[str, Any]]:
    """Return seven forecast days starting today.

    Count preparation on its planned day and fixed events on their actual day.
    Daily independent preparation occurrences count on their anchor date.
    Keep official deadline counts independent from estimates of workload.
    Only open, confirmed must_do/event tasks are counted; needs_review items
    do not inflate the forecast.

    The minute reading separates four things and never invents the rest:

    * ``fixed_minutes`` — known fixed occupancy.  ``duration_minutes`` is used
      only when a caller explicitly supplies it; ordinary task snapshots only
      have start/due points, so those are counted in ``fixed_unknown_count``.
    * ``scheduled_minutes`` — unfinished personal-plan minutes placed on this
      day (all unfinished segments / study parts for the day, counted once).
    * ``pending_minutes`` — template estimates of preparation tasks that have
      no personal plan yet.  A task with a plan is scheduled work and is not
      also counted as pending, on its anchor day or any other day.
    * ``remaining_minutes`` — ``day_budget_minutes`` minus the known minute
      total.  It is an explicitly labelled coarse reference (not confirmed
      availability).  Unknown-duration items are not assigned a made-up
      duration; ``remaining_is_upper_bound`` says the remainder is only an
      upper bound until those are known.

    ``deadline_count``/``official_count`` keep their old meaning: a prep task
    is estimate-only and never becomes an official deadline.
    """

    today = now.astimezone(SH).date()
    budget = max(0, int(day_budget_minutes))
    days: dict[date, dict[str, Any]] = {}
    buckets: dict[date, dict[str, dict[str, Any]]] = {}
    for offset in range(start_offset, start_offset + 7):
        current = today + timedelta(days=offset)
        days[current] = {
            "date": current.isoformat(),
            "weekday": current.isoweekday(),
            "weekday_label": WEEKDAY_LABELS[current.weekday()],
            "is_today": offset == 0,
            "deadline_count": 0,
            "official_count": 0,
            "plan_count": 0,
            "event_count": 0,
            "prep_count": 0,
            "daily_prep_count": 0,
            "items": [],
            # Minute reading (coarse, see docstring).
            "budget_minutes": budget,
            "fixed_minutes": 0,
            "scheduled_minutes": 0,
            "pending_minutes": 0,
            "used_minutes": 0,
            "remaining_minutes": budget,
            "over_minutes": 0,
            "fixed_unknown_count": 0,
            "scheduled_unknown_count": 0,
            "pending_unknown_count": 0,
            "deadline_unknown_count": 0,
            "unknown_duration_count": 0,
            "remaining_is_upper_bound": False,
        }
        buckets[current] = {}
    for task in tasks:
        if task.get("user_status") != "open":
            continue
        if task.get("display_status") not in {"must_do", "event"}:
            continue
        # Linked preparation tasks are estimate-only since 0.17.  They never
        # count as an official deadline in the capacity forecast (the event
        # itself remains untouched and keeps its own date).
        is_prep = isinstance(task.get("prep_for"), dict)
        deadline_day = None if is_prep else _point_date(task.get("deadline"))
        if deadline_day in days:
            days[deadline_day]["official_count"] += 1
        plan = task.get("plan") or {}
        # All unfinished plan segments belonging to each future day.  The old
        # code kept only one segment per day; summing them is required for the
        # minute total while plan_count stays one per task/day as before.
        per_day: dict[date, list[dict[str, Any]]] = {}
        if not plan_details(task)["conflict"]:
            study = plan.get("study",{})
            for segment in (study["parts"] if study.get("scheduled") else plan.get("segments") or [plan]):
                if segment.get("result"):
                    continue
                day = _point_date(segment)
                if day and day >= today:
                    per_day.setdefault(day, []).append(segment)
        event_day = _point_date(task.get("event_start"))
        anchor_day = None
        if is_prep:
            raw_anchor = (task.get("recurrence") or {}).get("anchor_date")
            if isinstance(raw_anchor, str):
                try:
                    anchor_day = date.fromisoformat(raw_anchor)
                except ValueError:
                    anchor_day = None

        def entry_for(day: date) -> dict[str, Any]:
            return buckets[day].setdefault(
                task["id"],
                {
                    "id": task["id"],
                    "title": task.get("title") or "",
                    "deadline": task.get("deadline"),
                    "event_start": task.get("event_start"),
                    "kinds": [],
                    "plan": per_day[day][0] if day in per_day else task.get("plan"),
                    "recurrence": task.get("recurrence"),
                    # Minute attribution for this task on this day.
                    "minutes": 0,
                    "minutes_kind": None,
                    "duration_unknown": False,
                },
            )

        # 已安排工作: unfinished personal-plan minutes on each day they are set.
        for day, segments in per_day.items():
            if day not in days:
                continue
            entry = entry_for(day)
            entry["kinds"].append("plan")
            days[day]["plan_count"] += 1
            known = 0
            unknown = False
            for segment in segments:
                value = _positive_minutes(segment.get("minutes"))
                if value is None:
                    unknown = True
                else:
                    known += value
            if known:
                days[day]["scheduled_minutes"] += known
                entry["minutes"] += known
                entry["minutes_kind"] = "scheduled"
            if unknown:
                days[day]["scheduled_unknown_count"] += 1
                entry["duration_unknown"] = True

        # 固定占用: fixed event day.  Only an explicit confirmed duration is
        # counted as minutes; otherwise the item is kept and marked unknown.
        if event_day in days:
            entry = entry_for(event_day)
            entry["kinds"].append("event")
            days[event_day]["event_count"] += 1
            fixed = _confirmed_fixed_minutes(task)
            if fixed is not None:
                days[event_day]["fixed_minutes"] += fixed
                entry["minutes"] += fixed
                entry["minutes_kind"] = entry["minutes_kind"] or "fixed"
            else:
                days[event_day]["fixed_unknown_count"] += 1
                entry["duration_unknown"] = True

        # A due date with no personal plan is fixed to that day but its effort
        # is unknown; do not turn the clock time into minutes or drop the day.
        if not is_prep and deadline_day in days and not per_day:
            entry = entry_for(deadline_day)
            entry["kinds"].append("deadline")
            days[deadline_day]["deadline_count"] += 1
            days[deadline_day]["deadline_unknown_count"] += 1
            entry["duration_unknown"] = True

        # 待安排估时: an unscheduled preparation occurrence belongs to its
        # anchor date (or today when it has no anchor / is overdue).  If the
        # task has any personal plan it is already 已安排工作 — never add the
        # estimate again, even when the plan is on another day.
        if is_prep and not per_day:
            prep_day = anchor_day or today
            if prep_day < today:
                prep_day = today
            if prep_day in days:
                entry = entry_for(prep_day)
                entry["kinds"].append("prep")
                days[prep_day]["prep_count"] += 1
                rule = task.get("recurrence") if isinstance(task.get("recurrence"), dict) else {}
                if rule.get("independent") is True or rule.get("freq") == "daily":
                    days[prep_day]["daily_prep_count"] += 1
                estimate = _prep_estimate_minutes(task)
                if estimate is not None:
                    days[prep_day]["pending_minutes"] += estimate
                    entry["minutes"] += estimate
                    entry["minutes_kind"] = entry["minutes_kind"] or "pending"
                else:
                    days[prep_day]["pending_unknown_count"] += 1
                    entry["duration_unknown"] = True
    for day, data in days.items():
        items = list(buckets[day].values())
        items.sort(key=lambda item: str(
            (item.get("plan") or {}).get("at") if "plan" in item["kinds"] else (item.get("deadline") or {}).get("at")
            or (item.get("event_start") or {}).get("at")
            or "9999"
        ))
        data["items"] = items
        data["unknown_duration_count"] = sum(1 for item in items if item.get("duration_unknown"))
        data["remaining_is_upper_bound"] = data["unknown_duration_count"] > 0
        used = data["fixed_minutes"] + data["scheduled_minutes"] + data["pending_minutes"]
        data["used_minutes"] = used
        data["remaining_minutes"] = max(0, budget - used)
        data["over_minutes"] = max(0, used - budget)
        load = data["deadline_count"] + data["event_count"] + data["plan_count"] + data["prep_count"]
        count_level = 0 if load <= 0 else 1 if load == 1 else 2 if load == 2 else 3 if load == 3 else 4
        # Keep the old per-item severity (unknown-duration items still count
        # as one item each) and let long known work raise it by minutes too.
        level = max(count_level, _minute_level(used, budget))
        data["level"] = level
        data["weather"] = WEATHER_LABELS[level]
        data["overloaded"] = level >= 3
        minute_note = ""
        if data["pending_minutes"]:
            minute_note = f"，待安排估时 {data['pending_minutes']} 分钟"
        elif data["scheduled_minutes"]:
            minute_note = f"，已安排工作 {data['scheduled_minutes']} 分钟"
        if not data["overloaded"]:
            data["advice"] = ""
        elif data["is_today"]:
            data["advice"] = f"今天安排了 {load} 件{minute_note}，点开看看今天还能做什么。"
        else:
            data["advice"] = f"{data['weekday_label']}太挤了（{load} 件{minute_note}），可以提前安排准备时间。"
    return [days[today + timedelta(days=start_offset + i)] for i in range(7)]


def _manual_task(task: dict[str, Any]) -> bool:
    return any(
        isinstance(e, dict) and e.get("platform") == "manual"
        for e in task.get("evidence") or []
    )


def _anchor(task: dict[str, Any]) -> datetime | None:
    """The primary occurrence date of a task for weekday-based habits."""

    deadline = task.get("deadline") or {}
    event = task.get("event_start") or {}
    if task.get("ai_category") == "event" and event.get("at"):
        return _as_datetime(event.get("at"))
    for point in (deadline, event):
        at = _as_datetime(point.get("at"))
        if at:
            return at
    return None


def _habit_key(title: str, weekday: int) -> str:
    raw = f"{normalize_for_match(title)}|{weekday}".encode("utf-8")
    return "habit_" + hashlib.sha1(raw).hexdigest()[:12]


def find_habit_suggestions(
    tasks: list[dict[str, Any]], dismissed: set[str] | None = None, *, now: datetime
) -> list[dict[str, Any]]:
    """Suggest weekly recurrence after two manual entries for the same weekday."""

    dismissed = dismissed or set()
    groups: dict[tuple[str, int], list[tuple[dict[str, Any], datetime]]] = defaultdict(list)
    for task in tasks:
        anchor = _anchor(task)
        if anchor is None:
            continue
        if anchor.date() < now.date() - timedelta(days=60):
            continue
        title_key = normalize_for_match(task.get("title") or "")
        if not title_key:
            continue
        groups[(title_key, anchor.isoweekday())].append((task, anchor))
    suggestions: list[dict[str, Any]] = []
    for (title_key, weekday), entries in groups.items():
        key = _habit_key(entries[-1][0].get("title") or "", weekday)
        if key in dismissed:
            continue
        # Once the series is recurring, never ask again for it.
        if any(task.get("recurrence") for task, _ in entries):
            continue
        manual = [
            (task, at) for task, at in entries
            if _manual_task(task) and task.get("user_status") != "dismissed"
        ]
        open_manual = [(task, at) for task, at in manual if task.get("user_status") == "open"]
        if len(manual) < 2 or len({at.date() for _, at in manual}) < 2 or not open_manual:
            continue
        target_task, target_at = max(
            open_manual, key=lambda pair: (str(pair[0].get("created_at") or ""), pair[1])
        )
        times = {
            at.strftime("%H:%M")
            for task, at in manual
            if ((task.get("deadline") if task.get("ai_category") != "event" else task.get("event_start")) or {}).get("precision") == "datetime"
        }
        clock = next(iter(times)) if len(times) == 1 else None
        weekday_label = WEEKDAY_LABELS[weekday - 1]
        time_text = f" {clock}" if clock else ""
        suggestions.append({
            "key": key,
            "task_id": target_task["id"],
            "title": target_task.get("title") or "",
            "weekday": weekday,
            "weekday_label": weekday_label,
            "time": clock,
            "occurrences": len(manual),
            "message": (
                f"你最近 {len(manual)} 次手动记录了「{target_task.get('title') or ''}」"
                f"（{weekday_label}{time_text}）。要不要设为每{weekday_label}{time_text}重复？"
            ),
        })
    return sorted(suggestions, key=lambda item: item["weekday"])
