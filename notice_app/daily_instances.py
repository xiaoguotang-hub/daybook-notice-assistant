"""Materialise daily recurring tasks as independent per-day instances.

Once a task is set to repeat daily, each day in the rolling window owns its
own task.  Completing one day never creates or changes another day.  The
series itself can still be paused, ended, or bounded by an inclusive end date
(``until_date`` / a phrase like ``到 1 月 5 日``) and by the linked event's
start for preparation tasks.  Bound/excluded copies are never deleted: they are
just not generated and are hidden from active views so an undo can restore
them with their edits and plans intact.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta
from typing import Any

from . import event_prep
from .recurrence import (
    event_occurrence_cap,
    normalize_recurrence,
    resolved_until_date,
    within_event_cap,
)
from .store import SHANGHAI

DAILY_WINDOW_DAYS = 8  # today + the seven days shown by the capacity forecast


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI)
    return parsed.astimezone(SHANGHAI)


def _point_date(point: Any) -> date | None:
    if not isinstance(point, dict):
        return None
    parsed = _parse_dt(point.get("at"))
    return parsed.date() if parsed else None


def _anchor_date(rule: dict[str, Any]) -> date | None:
    raw = rule.get("anchor_date")
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _occurrence_date(task: dict[str, Any], today: date) -> date:
    rule = task.get("recurrence") or {}
    anchor = _anchor_date(rule)
    if anchor is not None:
        return anchor
    if task.get("user_status") == "done":
        done = _parse_dt(task.get("completed_at"))
        if done is not None:
            return done.date()
    if task.get("ai_category") == "event":
        event = _point_date(task.get("event_start"))
        if event is not None:
            return event
    due = _point_date(task.get("deadline")) or _point_date(task.get("event_start"))
    return due or today


def _shift_point(point: Any, target: date) -> dict[str, Any] | None:
    if not isinstance(point, dict):
        return None
    parsed = _parse_dt(point.get("at"))
    shifted = dict(point)
    if parsed is not None:
        moved = datetime(
            target.year, target.month, target.day,
            parsed.hour, parsed.minute, parsed.second, parsed.microsecond,
            tzinfo=SHANGHAI,
        )
        shifted["at"] = moved.isoformat(timespec="seconds")
    return shifted


def _occurrence_id(series_id: str, day: date, used: set[str]) -> str:
    base = "t_day_" + hashlib.sha1(f"{series_id}|{day.isoformat()}".encode("utf-8")).hexdigest()[:14]
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = base + "_" + str(suffix)
        suffix += 1
    return candidate


def _series_key(task: dict[str, Any], rule: dict[str, Any]) -> tuple[str, str]:
    return str(rule.get("freq") or ""), str(rule.get("series_id") or task.get("id") or "")


def _candidate_time(task: dict[str, Any], day: date) -> datetime | None:
    """The task's own time on ``day`` (None for a date-only/floating task)."""
    times: list[datetime] = []
    for key in ("deadline", "event_start"):
        point = task.get(key)
        parsed = _parse_dt((point or {}).get("at")) if isinstance(point, dict) else None
        if parsed is not None:
            times.append(datetime(
                day.year, day.month, day.day,
                parsed.hour, parsed.minute, parsed.second, parsed.microsecond,
                tzinfo=SHANGHAI,
            ))
    return min(times) if times else None


def _series_event_cap(
    tasks_by_id: dict[str, dict[str, Any]],
    links: dict[str, dict[str, Any]],
    series_ids: set[str],
) -> dict[str, Any] | None:
    """Earliest linked-event cap for the preparation series, if any."""
    caps = []
    for event_id, link in links.items():
        if not (set(event_prep.link_task_ids(link)) & series_ids):
            continue
        cap = event_occurrence_cap(tasks_by_id.get(event_id))
        if cap is not None:
            caps.append(cap)
    if not caps:
        return None
    return min(caps, key=lambda cap: (cap["date"], cap["at"]))


def annotate_series_state(store: Any, tasks: list[dict[str, Any]], *, now: datetime | None = None) -> None:
    """Attach read-only ``series_hidden`` flags for active dashboard views.

    A series member is hidden (never deleted) when it is open and the series
    is paused/ended, when the occurrence lies after an inclusive end date, or
    when a linked preparation would fall after its event's cap.  Handled
    history (done/dismissed) is never hidden.
    """
    now = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    today = now.date()
    entries = [task for task in tasks if isinstance(task, dict)]
    by_id = {str(task.get("id")): task for task in entries}
    baselines: dict[tuple[str, str], date] = {}
    for task in entries:
        rule = task.get("recurrence")
        if not isinstance(rule, dict):
            continue
        norm = normalize_recurrence(rule)
        if norm is None:
            continue
        key = _series_key(task, norm)
        day = _occurrence_date(task, today)
        if key not in baselines or day < baselines[key]:
            baselines[key] = day
    links = event_prep.load_links(store)
    task_caps: dict[str, dict[str, Any]] = {}
    for event_id, link in links.items():
        cap = event_occurrence_cap(by_id.get(str(event_id)))
        if cap is None:
            continue
        for linked_id in event_prep.link_task_ids(link):
            task_caps[str(linked_id)] = cap
    for task in entries:
        task["series_hidden"] = False
        task.pop("series_state", None)
        if task.get("user_status") != "open":
            continue
        rule = task.get("recurrence")
        if not isinstance(rule, dict):
            continue
        norm = normalize_recurrence(rule)
        if norm is None:
            continue
        if norm.get("paused") is True or norm.get("ended") is True:
            task["series_hidden"] = True
            task["series_state"] = "paused" if norm.get("paused") else "ended"
            continue
        key = _series_key(task, norm)
        base = baselines.get(key) or _occurrence_date(task, today)
        until = resolved_until_date(norm, base)
        day = _occurrence_date(task, today)
        if until is not None and day > until:
            task["series_hidden"] = True
            task["series_state"] = "past_end"
            continue
        cap = task_caps.get(str(task.get("id")))
        if cap is None and isinstance(task.get("prep_for"), dict):
            # Serialized tasks decorated by event_prep can also find the cap
            # through prep_for (the raw store list has no prep_for field).
            cap = event_occurrence_cap(by_id.get(str(task["prep_for"].get("event_id") or "")))
        if cap is not None and not within_event_cap(day, _candidate_time(task, day), cap):
            task["series_hidden"] = True
            task["series_state"] = "past_event"


def _insert_occurrence(store: Any, template: dict[str, Any], *, task_id: str, day: date,
                       rule: dict[str, Any], stamp: str) -> None:
    conn = store.conn
    deadline = _shift_point(template.get("deadline"), day)
    event_start = _shift_point(template.get("event_start"), day)
    confirmed = 1 if template.get("review_confirmed") else 0
    conn.execute(
        """
        INSERT INTO tasks (
            id, created_at, updated_at, last_seen_at, ai_status, ai_category,
            title, action, steps_json, deadline_json, event_start_json,
            deadline_at, event_at, relevance_reason, confidence,
            review_flags_json, uncertainties_json, evidence_json, recurrence_json,
            user_status, snoozed_until, review_confirmed, confirmed_at,
            completed_at, dismissed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', NULL, ?, ?, NULL, NULL)
        """,
        (
            task_id, stamp, stamp, stamp,
            template.get("ai_status") or "must_do",
            template.get("ai_category") or "must_do",
            template.get("title") or "", template.get("action") or "",
            json.dumps(template.get("steps") or [], ensure_ascii=False),
            json.dumps(deadline, ensure_ascii=False) if deadline is not None else None,
            json.dumps(event_start, ensure_ascii=False) if event_start is not None else None,
            (deadline or {}).get("at"), (event_start or {}).get("at"),
            template.get("relevance_reason") or "",
            float(template.get("confidence") or 0.0),
            json.dumps(template.get("review_flags") or [], ensure_ascii=False),
            json.dumps(template.get("uncertainties") or [], ensure_ascii=False),
            json.dumps(template.get("evidence") or [], ensure_ascii=False),
            json.dumps(rule, ensure_ascii=False),
            confirmed, stamp if confirmed else None,
        ),
    )


def ensure_daily_occurrences(store: Any, *, now: datetime | None = None) -> list[str]:
    """Ensure daily series have independent open tasks for today .. +7 days.

    Idempotent: existing occurrence dates are never duplicated and completed,
    dismissed or edited days are left alone.  Paused and ended series generate
    nothing; an inclusive end date and a linked event's start date stop new
    copies from being created beyond the limit.  Returns ids of newly-created
    occurrences.
    """
    now = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    today = now.date()
    stamp = now.isoformat(timespec="seconds")
    created: list[str] = []
    with store._write_scope():
        tasks = store.list_tasks()
        tasks_by_id = {str(task["id"]): task for task in tasks}
        links = event_prep.load_links(store)
        groups: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
        for task in tasks:
            raw_rule = task.get("recurrence")
            if not isinstance(raw_rule, dict) or raw_rule.get("freq") != "daily":
                continue
            rule = normalize_recurrence(raw_rule)
            if rule is None:
                continue
            series_id = str(rule.get("series_id") or task["id"])
            rule["series_id"] = series_id
            groups.setdefault(series_id, []).append((task, rule))

        for series_id, members in groups.items():
            # Pausing/ending affects both automatic generation and display.
            # Handled history stays; open copies are hidden by annotation.
            if any(rule.get("ended") for _task, rule in members):
                continue
            if any(rule.get("paused") for _task, rule in members):
                continue
            dated: dict[str, date] = {}
            for task, _rule in members:
                dated[str(task["id"])] = _occurrence_date(task, today)
            start_day = min(dated.values())
            existing_dates = set(dated.values())
            used_ids = {str(task["id"]) for task in tasks}
            template_task, template_rule = next(
                ((task, rule) for task, rule in members if task.get("user_status") == "open"),
                members[0],
            )
            series_ids = {str(task["id"]) for task, _rule in members}
            anchor_map: dict[str, str] = {
                str(task["id"]): dated[str(task["id"])].isoformat() for task, _rule in members
            }
            # Resolve the inclusive end once for the whole series.  Every
            # member stores the canonical date from now on so a later year
            # rollover cannot re-interpret a bare month/day.
            until_candidates = [
                until for _task, rule in members
                if (until := resolved_until_date(rule, start_day)) is not None
            ]
            until = min(until_candidates) if until_candidates else None
            cap = _series_event_cap(tasks_by_id, links, series_ids | {series_id})

            # Existing daily tasks become independently completable occurrences
            # anchored on their own date.  last_next chain is discarded.
            for task, _rule in members:
                own_day = dated[str(task["id"])]
                fixed_rule = {
                    **normalize_recurrence(task.get("recurrence")),
                    "series_id": series_id,
                    "anchor_date": own_day.isoformat(),
                    "independent": True,
                }
                if until is not None:
                    fixed_rule["until_date"] = until.isoformat()
                    fixed_rule.pop("until_month_day", None)
                if task.get("recurrence") != fixed_rule:
                    store.conn.execute(
                        "UPDATE tasks SET recurrence_json=? WHERE id=?",
                        (json.dumps(fixed_rule, ensure_ascii=False), task["id"]),
                    )
                    task["recurrence"] = fixed_rule

            for offset in range(DAILY_WINDOW_DAYS):
                day = today + timedelta(days=offset)
                if day < start_day or day in existing_dates:
                    continue
                if until is not None and day > until:
                    continue
                if cap is not None and not within_event_cap(
                    day, _candidate_time(template_task, day), cap
                ):
                    continue
                new_rule = {
                    **normalize_recurrence(template_task.get("recurrence")),
                    "series_id": series_id,
                    "anchor_date": day.isoformat(),
                    "independent": True,
                }
                if until is not None:
                    new_rule["until_date"] = until.isoformat()
                    new_rule.pop("until_month_day", None)
                new_id = _occurrence_id(series_id, day, used_ids)
                _insert_occurrence(
                    store, template_task, task_id=new_id, day=day,
                    rule=new_rule, stamp=stamp,
                )
                used_ids.add(new_id)
                series_ids.add(new_id)
                existing_dates.add(day)
                anchor_map[new_id] = day.isoformat()
                created.append(new_id)

            # Keep prep association on every independent occurrence.  This
            # also preserves ids of occurrences that were edited before the
            # series was paused/ended (no destructive cleanup here).
            for event_id, link in links.items():
                linked_ids = set(event_prep.link_task_ids(link))
                if not (linked_ids & series_ids):
                    continue
                linked = sorted(
                    linked_ids | series_ids,
                    key=lambda tid: (anchor_map.get(tid, ""), tid),
                )
                if link.get("task_ids") != linked:
                    updated = dict(link)
                    updated["task_ids"] = linked
                    store.conn.execute(
                        "UPDATE app_meta SET value=? WHERE key=?",
                        (json.dumps(updated, ensure_ascii=False), event_prep.LINK_PREFIX + event_id),
                    )
    return created
