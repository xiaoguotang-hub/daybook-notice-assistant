"""Virtual recurrence expansion for M2 preview (no formal task generation)."""
from __future__ import annotations

import copy
import hashlib
from datetime import datetime, timedelta
from typing import Any

from notice_app.recurrence import next_occurrence, normalize_recurrence

from . import timeutil as tm


def _deadline_abs(task: dict[str, Any]) -> int | None:
    deadline = task.get("deadline")
    if isinstance(deadline, dict):
        deadline = deadline.get("at")
    if not isinstance(deadline, str) or not deadline.strip():
        return None
    try:
        return tm.parse_aware_iso(deadline)
    except ValueError:
        return None


def _dt(minute: int) -> datetime:
    return datetime.fromtimestamp(minute * 60, tm.TZ)


def _series_key(task: dict[str, Any]) -> str | None:
    rule = task.get("recurrence")
    if not isinstance(rule, dict):
        return None
    series = rule.get("series_id")
    if isinstance(series, str) and series.strip():
        return series.strip()
    task_id = task.get("id")
    return str(task_id) if task_id is not None else None


def expand_recurrences(
    raw: dict[str, Any],
    *,
    now: int,
    days: int = 7,
    existing_occurrences: set[tuple[str, int]] | None = None,
) -> dict[str, Any]:
    """Return a deep-copied raw input with virtual occurrences appended.

    A virtual occurrence is generated only inside [now, now+days) and only if
    the same (series, occurrence deadline) is not already present in the input
    or in ``existing_occurrences`` (for real Store data, including tasks that
    are not open/mapped in this preview).
    """
    data = copy.deepcopy(raw)
    tasks = data.get("tasks")
    if not isinstance(tasks, list):
        return {"raw": data, "report": {"virtual_created": 0, "deduped": 0, "series": [], "warnings": []}}
    warnings: list[str] = []
    existing: set[tuple[str, int]] = set(existing_occurrences or set())
    for task in tasks:
        if not isinstance(task, dict):
            continue
        key = _series_key(task)
        deadline = _deadline_abs(task)
        if key is not None and deadline is not None:
            existing.add((key, deadline))

    today = tm.local_date(now)
    horizon_end = tm.local_day_start(today + timedelta(days=days))
    by_series: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        rule = task.get("recurrence")
        if isinstance(rule, dict) and rule.get("independent") is True:
            # Daily instances are already materialised one per day (0.18.2).
            # They must never be virtualised again: a dismissed/completed day
            # is a deliberate gap, not a reason to re-create that demand.
            continue
        key = _series_key(task)
        if key is not None:
            by_series.setdefault(key, []).append(task)

    created: list[dict[str, Any]] = []
    deduped = 0
    series_report: list[dict[str, Any]] = []
    for series, members in sorted(by_series.items()):
        timed = []
        for task in members:
            deadline = _deadline_abs(task)
            if deadline is not None:
                timed.append((deadline, task))
        if not timed:
            warnings.append(f"周期系列 {series} 没有明确的日期时刻，未虚拟展开")
            continue
        timed.sort(key=lambda pair: pair[0])
        anchor_abs, template = timed[-1]
        normalized = normalize_recurrence(template.get("recurrence"))
        if normalized is None:
            warnings.append(f"周期系列 {series} 的 RRULE 无法识别，未虚拟展开")
            continue
        if normalized.get("precision") != "datetime" or not normalized.get("time"):
            warnings.append(f"周期系列 {series} 只有日期没有时刻，未擅自假设时间")
            continue
        try:
            anchor_dt = _dt(anchor_abs)
            candidate_dt = next_occurrence(normalized, anchor_dt, _dt(now))
        except (TypeError, ValueError):
            warnings.append(f"周期系列 {series} 的规则无法展开，未虚拟展开")
            continue
        made = 0
        skipped_existing = 0
        guard = 0
        while int(candidate_dt.timestamp() // 60) < horizon_end and guard < 32:
            guard += 1
            occurrence_abs = int(candidate_dt.timestamp() // 60)
            if occurrence_abs < now:
                try:
                    candidate_dt = next_occurrence(normalized, candidate_dt, _dt(now))
                except (TypeError, ValueError):
                    break
                continue
            marker = (series, occurrence_abs)
            if marker in existing:
                deduped += 1
                skipped_existing += 1
            else:
                clone = copy.deepcopy(template)
                raw_id = str(template.get("id") or "task")
                virtual_id = f"virtual:{series}:{occurrence_abs}"
                if len(virtual_id) > 180:
                    virtual_id = "virtual:" + hashlib.sha1(series.encode("utf-8")).hexdigest()[:12] + f":{occurrence_abs}"
                clone["id"] = virtual_id
                clone["deadline"] = tm.iso_text(occurrence_abs)
                clone["virtual"] = True
                clone["series_key"] = series
                clone["series_occurrence"] = occurrence_abs
                clone["source_task_id"] = template.get("id")
                # Preserve a task-anchored preferred/fixed arrangement relative
                # to the original deadline (never mutate the source template).
                delta = occurrence_abs - anchor_abs
                for key in ("fixed_start", "fixed_end", "preferred_start"):
                    value = template.get(key)
                    if isinstance(value, str):
                        try:
                            clone[key] = tm.iso_text(tm.parse_aware_iso(value) + delta)
                        except ValueError:
                            pass
                tasks.append(clone)
                existing.add(marker)
                created.append({"task_id": virtual_id, "series_key": series, "occurrence": tm.iso_text(occurrence_abs)})
                made += 1
            try:
                candidate_dt = next_occurrence(normalized, candidate_dt, _dt(now))
            except (TypeError, ValueError):
                break
        series_report.append(
            {
                "series_key": series,
                "virtual_created": made,
                "deduped_existing": skipped_existing,
            }
        )

    return {
        "raw": data,
        "report": {
            "virtual_created": len(created),
            "deduped": deduped,
            "series": series_report,
            "virtual_tasks": created,
            "warnings": warnings,
        },
    }
