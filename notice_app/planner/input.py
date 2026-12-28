"""Normalize untrusted preview inputs and scenario patches.

The normalizer separates *data gaps* (missing/zero estimates, date-only
deadlines, overdue work, ambiguous events) from malformed input.  Data gaps
are normal business results and stay outside the hard scheduling core.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from . import timeutil as tm

MAX_GRID_MINUTES = 60
MAX_CHUNK_MINUTES = 1440
MAX_CHUNK_COUNT = 100
MAX_TASKS = 80
MAX_BUSY = 200
MAX_WINDOWS = 200


@dataclass
class ValidationError(ValueError):
    """Structured invalid-input error returned as HTTP 400 by the service."""

    errors: list[dict[str, str]]

    def __str__(self) -> str:
        return "；".join(item.get("message", "") for item in self.errors)


@dataclass
class NormalizedInput:
    version: int
    now: int
    grid: int
    buffer_minutes: int
    break_minutes: int
    time_zone: str
    available: list[dict[str, Any]]
    tasks: list[dict[str, Any]] = field(default_factory=list)
    busy: list[dict[str, Any]] = field(default_factory=list)
    missing: list[dict[str, Any]] = field(default_factory=list)
    overdue: list[dict[str, Any]] = field(default_factory=list)
    horizon: dict[str, str] | None = None

    def coverage(self) -> dict[str, Any]:
        unknown_ids = sorted({item["task_id"] for item in self.missing if item.get("task_id")})
        overdue_ids = sorted({item["task_id"] for item in self.overdue if item.get("task_id")})
        excluded = sorted(set(unknown_ids) | set(overdue_ids))
        return {
            "included": len(self.tasks),
            "unknown": len(unknown_ids),
            "overdue": len(overdue_ids),
            "excluded": excluded,
            "missing": [dict(item) for item in self.missing],
            "overdue_items": [dict(item) for item in self.overdue],
        }


def _error(errors: list[dict[str, str]], field_path: str, code: str, message: str) -> None:
    errors.append({"field": field_path, "code": code, "message": message})


def _as_int(value: Any, *, field_path: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_path} 必须是整数")
    if value < minimum or value > maximum:
        raise ValueError(f"{field_path} 必须在 {minimum}–{maximum} 之间")
    return value


def _task_deadline(task: dict[str, Any]) -> tuple[str | None, str | None, str]:
    """Return (at_text, precision, missing_reason).

    Accepts both the sample's plain ISO string and the application's
    ``{at, precision, raw}`` point object.  Pure dates and declared
    date-precision day ends are never silently treated as explicit times.
    """
    deadline = task.get("deadline")
    precision = task.get("deadline_precision")
    if isinstance(deadline, dict):
        precision = precision or deadline.get("precision")
        at = deadline.get("at")
    else:
        at = deadline
    if precision:
        precision = str(precision).lower()
    if at is None or (isinstance(at, str) and at.strip().lower() in {"", "unknown", "none"}):
        return None, precision, "deadline_missing"
    if not isinstance(at, str):
        raise ValueError("deadline 必须是 ISO 时间或 {at, precision} 对象")
    text = at.strip()
    if tm._DATE_RE.fullmatch(text):
        return text, "date", "deadline_date_only"
    if precision in {"date", "day", "date_only"}:
        return text, precision, "deadline_date_only"
    return text, precision or "datetime", ""


def _merge_windows(windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge overlapping/adjacent available intervals, retaining their sources."""
    merged: list[dict[str, Any]] = []
    for window in sorted(windows, key=lambda w: (w["start"], w["end"], w["source"])):
        if merged and window["start"] <= merged[-1]["end"]:
            current = merged[-1]
            if window["end"] > current["end"]:
                current["end"] = window["end"]
            for source in window["sources"]:
                if source not in current["sources"]:
                    current["sources"].append(source)
        else:
            merged.append(
                {
                    "start": window["start"],
                    "end": window["end"],
                    "sources": list(window["sources"]),
                }
            )
    return merged


def normalize_input(raw: Any, *, include_horizon: bool = True) -> NormalizedInput:
    """Validate and normalize one planner input snapshot.

    Raises ``ValidationError`` for malformed API input.  Missing/ambiguous
    task data becomes ``NormalizedInput.missing`` or ``.overdue`` instead.
    """
    if not isinstance(raw, dict):
        raise ValidationError(
            [{"field": "$", "code": "type", "message": "输入必须是 JSON 对象"}]
        )
    errors: list[dict[str, str]] = []

    def capture(field_path: str, code: str, func: Any) -> Any:
        try:
            return func()
        except (ValueError, TypeError) as exc:
            _error(errors, field_path, code, str(exc))
            return None

    version = raw.get("version", 1)
    if version != 1:
        _error(errors, "version", "unsupported", "M1 目前只支持样例版本 1")
    timezone = raw.get("time_zone", tm.TIME_ZONE)
    if timezone != tm.TIME_ZONE:
        _error(errors, "time_zone", "unsupported", "M1 时区固定为 Asia/Shanghai")
    if raw.get("locale") not in (None, "zh-CN"):
        _error(errors, "locale", "unsupported", "M1 目前只支持 zh-CN")
    if "now" not in raw:
        _error(errors, "now", "required", "需要 now 作为计算时点")
    now = capture("now", "time_format", lambda: tm.parse_aware_iso(raw.get("now"), field="now"))

    def _grid() -> int:
        value = _as_int(raw.get("grid_minutes", 15), field_path="grid_minutes", minimum=1, maximum=MAX_GRID_MINUTES)
        return value

    grid = capture("grid_minutes", "range", _grid)
    buffer_minutes = capture(
        "buffer_minutes", "range",
        lambda: _as_int(raw.get("buffer_minutes", 0), field_path="buffer_minutes", minimum=0, maximum=240),
    )
    break_minutes = capture(
        "break_minutes", "range",
        lambda: _as_int(raw.get("break_minutes", 0), field_path="break_minutes", minimum=0, maximum=0),
    )

    raw_windows: list[dict[str, Any]] = []
    available_raw = raw.get("available", [])
    if not isinstance(available_raw, list):
        _error(errors, "available", "type", "available 必须是时段数组")
        available_raw = []
    if len(available_raw) > MAX_WINDOWS:
        _error(errors, "available", "too_many", f"可用时段最多 {MAX_WINDOWS} 条")
        available_raw = available_raw[:MAX_WINDOWS]
    for index, item in enumerate(available_raw):
        path = f"available[{index}]"
        try:
            if not isinstance(item, (list, tuple)) or len(item) != 3:
                raise ValueError("时段必须形如 [YYYY-MM-DD, HH:MM, HH:MM]")
            day_text, start_text, end_text = item
            day = tm.parse_local_date(day_text, field=f"{path}[0]")
            start_clock = tm.parse_clock(start_text, field=f"{path}[1]")
            end_clock = tm.parse_clock(end_text, field=f"{path}[2]")
            if start_clock == end_clock:
                raise ValueError("可用时段的起止时间不能相同")
            start = tm.local_minute(day, start_clock)
            end = tm.local_minute(day, end_clock)
            if end < start:
                end += 1440
            raw_windows.append(
                {"start": start, "end": end, "source": f"available:{index}", "sources": [f"available:{index}"]}
            )
        except (ValueError, TypeError) as exc:
            _error(errors, path, "time_format", str(exc))
    available = _merge_windows(raw_windows)

    raw_busy: list[dict[str, Any]] = []
    busy_raw = raw.get("busy", [])
    if busy_raw is None:
        busy_raw = []
    if not isinstance(busy_raw, list):
        _error(errors, "busy", "type", "busy 必须是固定占用数组")
        busy_raw = []
    if len(busy_raw) > MAX_BUSY:
        _error(errors, "busy", "too_many", f"固定占用最多 {MAX_BUSY} 条")
        busy_raw = busy_raw[:MAX_BUSY]
    busy_ids: set[str] = set()
    for index, item in enumerate(busy_raw):
        path = f"busy[{index}]"
        if not isinstance(item, dict):
            _error(errors, path, "type", "固定占用必须是对象")
            continue
        busy_id = item.get("id")
        if not isinstance(busy_id, str) or not busy_id.strip():
            _error(errors, f"{path}.id", "required", "固定占用需要非空 id")
            continue
        busy_id = busy_id.strip()
        if busy_id in busy_ids:
            _error(errors, f"{path}.id", "duplicate", f"固定占用 id 重复：{busy_id}")
            continue
        busy_ids.add(busy_id)
        try:
            start = tm.parse_aware_iso(item.get("start"), field=f"{path}.start")
            end = tm.parse_aware_iso(item.get("end"), field=f"{path}.end")
            if end <= start:
                raise ValueError("固定占用的结束时间必须晚于开始时间")
        except ValueError as exc:
            _error(errors, path, "time_format", str(exc))
            continue
        raw_busy.append(
            {
                "id": busy_id,
                "title": str(item.get("title") or busy_id),
                "start": start,
                "end": end,
                "kind": str(item.get("kind") or "fixed"),
                "location": str(item.get("location") or "").strip() or None,
                "resources": list(item.get("resources") or []) if isinstance(item.get("resources"), list) else [],
                "source_refs": copy.deepcopy(item.get("source_refs") or []),
            }
        )

    tasks_raw = raw.get("tasks", [])
    if not isinstance(tasks_raw, list):
        _error(errors, "tasks", "type", "tasks 必须是数组")
        tasks_raw = []
    if len(tasks_raw) > MAX_TASKS:
        _error(errors, "tasks", "too_many", f"事项最多 {MAX_TASKS} 条")
        tasks_raw = tasks_raw[:MAX_TASKS]

    tasks: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    overdue: list[dict[str, Any]] = []
    task_ids: set[str] = set()
    for index, item in enumerate(tasks_raw):
        path = f"tasks[{index}]"
        if not isinstance(item, dict):
            _error(errors, path, "type", "事项必须是对象")
            continue
        task_id = item.get("id")
        if not isinstance(task_id, str) or not task_id.strip():
            _error(errors, f"{path}.id", "required", "事项需要非空 id")
            continue
        task_id = task_id.strip()
        if task_id in task_ids:
            _error(errors, f"{path}.id", "duplicate", f"事项 id 重复：{task_id}")
            continue
        task_ids.add(task_id)
        title = str(item.get("title") or task_id)
        base = {
            "id": task_id,
            "task_id": task_id,
            "title": title,
            "deadline_official": item.get("deadline"),
            "deadline": None,
            "effective_deadline": None,
            "buffer_applied": 0,
            "chunk_minutes": None,
            "chunk_count": None,
            "release_at": None,
            "pinned": False,
            "fixed_start": None,
            "fixed_end": None,
            "evidence": str(item.get("evidence") or ""),
            "evidence_refs": copy.deepcopy(item.get("evidence_refs") or []),
        }
        try:
            deadline_text, precision, deadline_gap = _task_deadline(item)
        except ValueError as exc:
            _error(errors, f"{path}.deadline", "time_format", str(exc))
            continue
        if deadline_gap:
            missing.append(
                {
                    "task_id": task_id,
                    "title": title,
                    "field": "deadline",
                    "reason": deadline_gap,
                    "message": "只有日期，未擅自假定日末时刻" if deadline_gap == "deadline_date_only" else "缺少明确截止时间",
                }
            )
            continue
        try:
            deadline = tm.parse_aware_iso(deadline_text, field=f"{path}.deadline")
        except ValueError as exc:
            _error(errors, f"{path}.deadline", "time_format", str(exc))
            continue
        base["deadline"] = deadline
        base["deadline_iso"] = tm.iso_text(deadline)

        # Data gaps: overdue first (solver must not pretend a fresh target).
        try:
            chunk_minutes = item.get("chunk_minutes")
            chunk_count = item.get("chunk_count")
            estimate_gap = False
            if chunk_minutes is None or isinstance(chunk_minutes, bool) or not isinstance(chunk_minutes, int):
                if isinstance(chunk_minutes, bool) or (chunk_minutes is not None and not isinstance(chunk_minutes, int)):
                    raise ValueError("chunk_minutes 必须是整数")
                estimate_gap = True
                chunk_minutes = None
            elif chunk_minutes < 0:
                raise ValueError("chunk_minutes 不能为负数")
            elif chunk_minutes == 0:
                estimate_gap = True
            elif chunk_minutes > MAX_CHUNK_MINUTES:
                raise ValueError(f"chunk_minutes 不能超过 {MAX_CHUNK_MINUTES}")
            if chunk_count is None or isinstance(chunk_count, bool) or not isinstance(chunk_count, int):
                if isinstance(chunk_count, bool) or (chunk_count is not None and not isinstance(chunk_count, int)):
                    raise ValueError("chunk_count 必须是整数")
                estimate_gap = True
                chunk_count = None
            elif chunk_count < 0:
                raise ValueError("chunk_count 不能为负数")
            elif chunk_count == 0:
                estimate_gap = True
            elif chunk_count > MAX_CHUNK_COUNT:
                raise ValueError(f"chunk_count 不能超过 {MAX_CHUNK_COUNT}")
        except ValueError as exc:
            _error(errors, path, "range", str(exc))
            continue
        base["chunk_minutes"] = chunk_minutes if not estimate_gap else None
        base["chunk_count"] = chunk_count if not estimate_gap else None

        release_at = item.get("release_at")
        release_abs: int | None = None
        if release_at is not None:
            try:
                release_abs = tm.parse_aware_iso(release_at, field=f"{path}.release_at")
            except ValueError as exc:
                _error(errors, f"{path}.release_at", "time_format", str(exc))
                continue
        base["release_at"] = release_abs

        fixed_start_raw = item.get("fixed_start")
        fixed_end_raw = item.get("fixed_end")
        fixed_start = fixed_end = None
        if fixed_start_raw is not None or fixed_end_raw is not None:
            if fixed_start_raw is None or fixed_end_raw is None:
                _error(errors, path, "fixed_pair", "fixed_start 和 fixed_end 必须同时提供")
                continue
            try:
                fixed_start = tm.parse_aware_iso(fixed_start_raw, field=f"{path}.fixed_start")
                fixed_end = tm.parse_aware_iso(fixed_end_raw, field=f"{path}.fixed_end")
                if fixed_end <= fixed_start:
                    raise ValueError("fixed_end 必须晚于 fixed_start")
                if estimate_gap or chunk_count != 1 or chunk_minutes != fixed_end - fixed_start:
                    raise ValueError("固定工作块只支持一段，且时长必须等于 fixed_end - fixed_start")
            except ValueError as exc:
                _error(errors, path, "fixed_block", str(exc))
                continue

        # Overdue takes precedence over missing estimate for the headline;
        # the missing data is still surfaced in the same item's details.
        if deadline <= now:
            overdue_item = {
                "task_id": task_id,
                "title": title,
                "deadline": tm.iso_text(deadline),
                "reason": "overdue_deadline",
                "message": "已超过原截止时间，需要补填新的个人处理目标",
                "missing_estimate": bool(estimate_gap),
            }
            overdue.append(overdue_item)
            continue
        if estimate_gap:
            missing.append(
                {
                    "task_id": task_id,
                    "title": title,
                    "field": "estimate",
                    "reason": "estimate_missing",
                    "message": "估时为 0 或未填写，不能当作零工时排入",
                }
            )
            continue

        explicitly_pinned_by_window = False
        if fixed_start is not None:
            explicitly_pinned_by_window = True
            base["pinned"] = True
            base["fixed_start"] = fixed_start
            base["fixed_end"] = fixed_end
        else:
            # A one-chunk task whose release/deadline exactly delimit one chunk
            # has only one possible placement (e.g. the reserved lab slot).  It
            # is still normal work, but a submission buffer cannot move it.
            explicitly_pinned_by_window = (
                chunk_count == 1
                and release_abs is not None
                and deadline - release_abs == chunk_minutes
            )
        buffer_applies = item.get("buffer_applies")
        if not isinstance(buffer_applies, bool):
            buffer_applies = not explicitly_pinned_by_window
        applied_buffer = buffer_minutes if buffer_applies else 0
        effective_deadline = deadline - applied_buffer
        base["buffer_applied"] = applied_buffer
        base["effective_deadline"] = effective_deadline
        base["effective_deadline_iso"] = tm.iso_text(effective_deadline)
        base["buffer_applies"] = buffer_applies
        base["pinned_window"] = bool(fixed_start is None and explicitly_pinned_by_window)
        base["order"] = index
        tasks.append(base)

    if errors:
        raise ValidationError(errors)
    assert now is not None and grid is not None and buffer_minutes is not None and break_minutes is not None
    horizon = None
    if include_horizon:
        first_day = tm.local_date(now)
        horizon = {
            "start": first_day.isoformat(),
            "end": (first_day + timedelta(days=7)).isoformat(),
        }
    return NormalizedInput(
        version=1,
        now=now,
        grid=grid,
        buffer_minutes=buffer_minutes,
        break_minutes=break_minutes,
        time_zone=tm.TIME_ZONE,
        available=available,
        tasks=sorted(tasks, key=lambda t: (t["id"], t["order"])),
        busy=sorted(raw_busy, key=lambda b: (b["start"], b["id"])),
        missing=missing,
        overdue=overdue,
        horizon=horizon,
    )


def apply_scenario(raw: dict[str, Any], scenario: dict[str, Any] | None) -> dict[str, Any]:
    """Return a deep-copied scenario input without mutating the original.

    Sample compatibility: ``extra`` appends one availability window and
    ``<task_id>_deadline`` replaces only that task's deadline in the copy.
    """
    data = copy.deepcopy(raw)
    if scenario is None:
        return data
    patch = scenario.get("patch") or {}
    if not isinstance(patch, dict):
        raise ValidationError([{"field": "patch", "code": "type", "message": "情景 patch 必须是对象"}])
    if "extra" in patch:
        extra = patch["extra"]
        if not isinstance(extra, list) or len(extra) != 3:
            raise ValidationError([{"field": "patch.extra", "code": "type", "message": "extra 必须是 [日期, 开始, 结束]"}])
        data.setdefault("available", []).append(copy.deepcopy(extra))
    for key, value in patch.items():
        if key == "extra":
            continue
        if key.endswith("_deadline"):
            task_id = key[: -len("_deadline")]
            matched = [task for task in data.get("tasks", []) if task.get("id") == task_id]
            if not matched:
                raise ValidationError(
                    [{"field": f"patch.{key}", "code": "unknown_task", "message": f"情景引用了不存在的任务：{task_id}"}]
                )
            for task in matched:
                task["deadline"] = value
        else:
            raise ValidationError(
                [{"field": f"patch.{key}", "code": "unsupported_patch", "message": f"M1 样例暂不支持 patch：{key}"}]
            )
    return data


def local_stop_absolute(normalized: NormalizedInput, stop_date: date, stop_clock: str) -> tuple[int, int]:
    """Resolve a stop_work date + HH:MM to (absolute timestamp, local-day end)."""
    start = tm.local_minute(stop_date, tm.parse_clock(stop_clock, field="stop"))
    return start, tm.next_midnight(start)
