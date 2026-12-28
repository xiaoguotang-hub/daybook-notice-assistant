"""M2 normalized model: timetable/ICS, resources, travel, splits, locks, recurrence."""
from __future__ import annotations

import copy
import heapq
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from .constraints import locked_conflicts
from .ics import parse_ics
from .input import NormalizedInput, ValidationError, normalize_input
from .recurrence_m2 import expand_recurrences
from .timetable import expand_timetable
from . import timeutil as tm

MAX_SPLIT_OPTIONS = 128
MAX_ESTIMATE_MINUTES = 10_080


@dataclass
class M2Model:
    raw: dict[str, Any]
    base: NormalizedInput
    tasks: list[dict[str, Any]]
    busy: list[dict[str, Any]]
    resources: dict[str, dict[str, Any]] = field(default_factory=dict)
    resource_allowed: dict[str, set[int] | None] = field(default_factory=dict)
    resource_windows: list[dict[str, Any]] = field(default_factory=list)
    travel: dict[tuple[str, str], int] = field(default_factory=dict)
    travel_enabled: bool = False
    recurrence_report: dict[str, Any] = field(default_factory=dict)
    timetable_report: dict[str, Any] = field(default_factory=dict)
    ics_report: dict[str, Any] | None = None
    ics_included: bool = False
    split_report: dict[str, Any] = field(default_factory=dict)
    fixed_conflicts: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    incomplete_reasons: list[str] = field(default_factory=list)
    m2_active: bool = False

    @property
    def grid(self) -> int:
        return self.base.grid

    @property
    def now(self) -> int:
        return self.base.now

    @property
    def buffer_minutes(self) -> int:
        return self.base.buffer_minutes

    @property
    def available(self) -> list[dict[str, Any]]:
        return self.base.available

    def coverage(self) -> dict[str, Any]:
        return self.base.coverage()


def has_m2_features(raw: dict[str, Any]) -> bool:
    """Return True when M2 assumptions/fields are present in a raw input."""
    for key in (
        "weekly_classes",
        "weekly_rules",
        "timetable_exceptions",
        "exam_weeks",
        "term_start",
        "resources",
        "resource_windows",
        "travel_times",
        "travel_enabled",
        "locked_blocks",
        "ics_text",
    ):
        value = raw.get(key)
        if value not in (None, "", [], {}, False):
            return True
    for task in raw.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        if task.get("recurrence") or task.get("virtual"):
            return True
        for key in (
            "estimated_minutes",
            "min_chunk_minutes",
            "max_chunk_minutes",
            "max_chunks",
            "splittable",
            "depends_on",
            "location",
            "resources",
            "preferred_start",
        ):
            value = task.get(key)
            if value not in (None, "", [], {}):
                return True
    return False


def _partitions(
    remaining: int,
    min_chunk: int,
    max_chunk: int,
    max_parts: int,
    *,
    limit: int = MAX_SPLIT_OPTIONS,
) -> tuple[list[tuple[int, ...]], bool]:
    """All nondecreasing integer partitions summing to remaining (capped)."""
    results: list[tuple[int, ...]] = []
    truncated = False

    def visit(rem: int, lowest: int, left: int, parts: list[int]) -> None:
        nonlocal truncated
        if len(results) >= limit:
            truncated = True
            return
        if rem == 0:
            results.append(tuple(parts))
            return
        if left <= 0 or rem < lowest or rem > left * max_chunk:
            return
        upper = min(max_chunk, rem)
        for value in range(lowest, upper + 1):
            rest = rem - value
            if rest and (left - 1) <= 0:
                continue
            if rest and rest < value:
                continue
            if rest and rest > (left - 1) * max_chunk:
                continue
            parts.append(value)
            visit(rest, value, left - 1, parts)
            parts.pop()
            if truncated:
                return

    visit(remaining, min_chunk, max_parts, [])
    return results, truncated


def _parse_int(value: Any, field: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} 必须是整数")
    if value < minimum or value > maximum:
        raise ValueError(f"{field} 必须在 {minimum}–{maximum} 之间")
    return value


def _resource_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"{field} 必须是字符串数组")
    result: list[str] = []
    for item in value:
        text = item.strip()
        if text and text not in result:
            result.append(text)
    return result


class TravelNetwork(dict):
    """Immutable after validation. Only direct measurements are serialized."""

    def __init__(self, edges):
        super().__init__(edges)
        self.outgoing = {}
        for (a, b), minutes in edges.items():
            self.outgoing.setdefault(a, []).append((b, minutes))
        self.distances = {}

    def via(self, start, end):
        if start not in self.outgoing:
            return None
        if start not in self.distances:
            best = {start: 0}
            queue = [(0, start)]
            while queue:
                elapsed, node = heapq.heappop(queue)
                if elapsed != best[node]:
                    continue
                for dest, weight in self.outgoing.get(node, ()):
                    total = elapsed + weight
                    if dest not in best or total < best[dest]:
                        best[dest] = total
                        heapq.heappush(queue, (total, dest))
            self.distances[start] = best
        return self.distances[start].get(end)


def _travel_required(
    travel_enabled: bool,
    travel: dict[tuple[str, str], int],
    from_location: str | None,
    to_location: str | None,
) -> tuple[int | None, str | None]:
    """Return required travel minutes or (None, reason)."""
    if not travel_enabled:
        return 0, None
    if not from_location or not to_location:
        return None, "location_missing"
    if from_location == to_location:
        return 0, None
    required = travel.get((from_location, to_location))
    if required is None and isinstance(travel, TravelNetwork):
        required = travel.via(from_location, to_location)
    if required is None:
        return None, "travel_unknown"
    return required, None


def _fixed_pair_conflict(item_a: dict[str, Any], item_b: dict[str, Any]) -> dict[str, Any] | None:
    overlap = tm.overlap_minutes(item_a["start"], item_a["end"], item_b["start"], item_b["end"])
    if overlap > 0:
        return {
            "kind": "locked_overlap",
            "title": f"「{item_a['title']}」与「{item_b['title']}」相撞",
            "a_id": item_a["id"],
            "b_id": item_b["id"],
            "blocking_ids": [item_a["id"], item_b["id"]],
            "overlap_minutes": overlap,
            "overlap_start": tm.iso_text(max(item_a["start"], item_b["start"])),
            "overlap_end": tm.iso_text(min(item_a["end"], item_b["end"])),
            "message": f"「{item_a['title']}」与「{item_b['title']}」重叠 {overlap} 分钟，固定块不能移动，也不会被悄悄合并。",
        }
    return None


def _fixed_travel_conflict(
    item_a: dict[str, Any],
    item_b: dict[str, Any],
    *,
    travel_enabled: bool,
    travel: dict[tuple[str, str], int],
) -> dict[str, Any] | None:
    if not travel_enabled:
        return None
    if item_a["end"] <= item_b["start"]:
        earlier, later = item_a, item_b
    elif item_b["end"] <= item_a["start"]:
        earlier, later = item_b, item_a
    else:
        return None  # overlap is reported separately
    required, reason = _travel_required(
        travel_enabled, travel, earlier.get("location"), later.get("location")
    )
    gap = later["start"] - earlier["end"]
    if reason is None and required is not None and gap >= required:
        return None
    if reason == "location_missing":
        message = f"「{earlier['title']}」与「{later['title']}」之间地点未知，未假设可以瞬移。"
    elif reason == "travel_unknown":
        message = (
            f"从「{earlier['title']}」的地点「{earlier.get('location')}」到「{later['title']}」的"
            f"「{later.get('location')}」未提供通勤时间，未假设为 0。"
        )
    else:
        message = (
            f"「{earlier['title']}」到「{later['title']}」需要通勤 {required} 分钟，"
            f"但固定安排之间只剩 {max(0, gap)} 分钟。"
        )
    return {
        "kind": "travel_conflict",
        "title": f"「{earlier['title']}」→「{later['title']}」通勤不足或未知",
        "a_id": earlier["id"],
        "b_id": later["id"],
        "blocking_ids": [earlier["id"], later["id"]],
        "required_minutes": required,
        "available_gap_minutes": max(0, gap),
        "reason": reason or "travel_insufficient",
        "message": message,
    }


def build_m2_model(
    raw: dict[str, Any],
    *,
    expand_recurrences_flag: bool = True,
    days: int | None = None,
) -> M2Model:
    if not isinstance(raw, dict):
        raise ValidationError([{"field": "$", "code": "type", "message": "输入必须是 JSON 对象"}])
    data = copy.deepcopy(raw)
    # Parse now early through the same strict parser as M1.
    try:
        now = tm.parse_aware_iso(data.get("now"), field="now")
    except ValueError as exc:
        raise ValidationError([{"field": "now", "code": "time_format", "message": str(exc)}]) from exc
    if days is None:
        days = 7
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 7:
        raise ValidationError([{"field": "days", "code": "range", "message": "days 必须是 1–7 的整数"}])
    today = tm.local_date(now)
    horizon_end = tm.local_day_start(today + timedelta(days=days))

    recurrence_report: dict[str, Any] = {"virtual_created": 0, "deduped": 0, "series": [], "warnings": []}
    if expand_recurrences_flag:
        expanded = expand_recurrences(data, now=now, days=days)
        data = expanded["raw"]
        recurrence_report = expanded["report"]

    # Timetable and ICS become temporary busy blocks before M1 normalization.
    timetable = expand_timetable(data, now=now, days=days)
    data.setdefault("busy", [])
    if not isinstance(data["busy"], list):
        raise ValidationError([{"field": "busy", "code": "type", "message": "busy 必须是固定占用数组"}])
    data["busy"].extend(timetable["busy"])

    ics_report: dict[str, Any] | None = None
    ics_included = False
    ics_text = data.get("ics_text")
    if ics_text not in (None, ""):
        if not isinstance(ics_text, str):
            raise ValidationError([{"field": "ics_text", "code": "type", "message": "ics_text 必须是本地 ICS 文本"}])
        ics_report = parse_ics(
            ics_text,
            window_start=tm.local_day_start(today),
            window_end=horizon_end,
        )
        ics_included = bool(data.get("ics_include", True))
        if ics_included:
            for event in ics_report["events"]:
                start = tm.parse_aware_iso(event["start"])
                end = tm.parse_aware_iso(event["end"])
                data["busy"].append(
                    {
                        "id": f"ics:{event['uid']}:{start}",
                        "title": event["title"],
                        "start": event["start"],
                        "end": event["end"],
                        "kind": "ics",
                        "location": event.get("location"),
                        "resources": [],
                        "source_refs": [
                            {
                                "kind": "ics",
                                "uid": event["uid"],
                                "occurrence_id": event["occurrence_id"],
                            }
                        ],
                    }
                )

    # Build a proxy raw for M1 normalization.  Task-rule estimates need a
    # positive chunk; the M2 split layer reads the original raw fields again.
    raw_tasks = data.get("tasks")
    if raw_tasks is None:
        raw_tasks = []
        data["tasks"] = []
    if not isinstance(raw_tasks, list):
        raise ValidationError([{"field": "tasks", "code": "type", "message": "tasks 必须是数组"}])
    proxy_tasks: list[dict[str, Any]] = []
    for index, task in enumerate(raw_tasks):
        if not isinstance(task, dict):
            proxy_tasks.append(task)
            continue
        item = copy.deepcopy(task)
        path = f"tasks[{index}]"
        if item.get("fixed_start") is not None:
            # Keep the fixed duration proxy exactly; M2 split override is not
            # allowed on a pinned plan.
            if "estimated_minutes" in item:
                try:
                    est = _parse_int(item["estimated_minutes"], f"{path}.estimated_minutes", minimum=0, maximum=MAX_ESTIMATE_MINUTES)
                except ValueError as exc:
                    raise ValidationError([{"field": f"{path}.estimated_minutes", "code": "range", "message": str(exc)}]) from exc
                try:
                    fs = tm.parse_aware_iso(item.get("fixed_start"))
                    fe = tm.parse_aware_iso(item.get("fixed_end"))
                except ValueError:
                    fs = fe = None
                if fs is not None and fe is not None and est != fe - fs:
                    raise ValidationError(
                        [{"field": f"{path}.estimated_minutes", "code": "locked", "message": "已锁定/保留的固定计划不能在此改总估时；请先确认原任务里的计划"}]
                    )
            proxy_tasks.append(item)
            continue
        if "estimated_minutes" in item:
            try:
                estimate = _parse_int(
                    item["estimated_minutes"],
                    f"{path}.estimated_minutes",
                    minimum=0,
                    maximum=MAX_ESTIMATE_MINUTES,
                )
            except ValueError as exc:
                raise ValidationError([{"field": f"{path}.estimated_minutes", "code": "range", "message": str(exc)}]) from exc
            item["chunk_minutes"] = estimate
            item["chunk_count"] = 1
        proxy_tasks.append(item)
    proxy = copy.deepcopy(data)
    proxy["tasks"] = proxy_tasks
    # Remove keys M1 would reject if an all-day/etc. M2-only value exists; M1
    # ignores unknown top-level fields already, so nothing else is needed.
    base = normalize_input(proxy)

    # Resources and their availability.
    errors: list[dict[str, str]] = []
    resources: dict[str, dict[str, Any]] = {}
    raw_resources = data.get("resources", [])
    if raw_resources is None:
        raw_resources = []
    if not isinstance(raw_resources, list):
        errors.append({"field": "resources", "code": "type", "message": "resources 必须是数组"})
        raw_resources = []
    for index, item in enumerate(raw_resources):
        field = f"resources[{index}]"
        if not isinstance(item, dict):
            errors.append({"field": field, "code": "type", "message": "资源必须是对象"})
            continue
        rid = str(item.get("id") or "").strip()
        if not rid or len(rid) > 100:
            errors.append({"field": f"{field}.id", "code": "value", "message": "资源需要有效 id"})
            continue
        if rid in resources:
            errors.append({"field": f"{field}.id", "code": "duplicate", "message": f"资源 id 重复：{rid}"})
            continue
        resources[rid] = {
            "id": rid,
            "name": str(item.get("name") or rid).strip() or rid,
            "kind": str(item.get("kind") or "equipment"),
        }
    resource_windows: list[dict[str, Any]] = []
    resource_allowed: dict[str, set[int] | None] = {rid: None for rid in resources}
    raw_resource_windows = data.get("resource_windows", [])
    if raw_resource_windows is None:
        raw_resource_windows = []
    if not isinstance(raw_resource_windows, list):
        errors.append({"field": "resource_windows", "code": "type", "message": "resource_windows 必须是数组"})
        raw_resource_windows = []
    temp_allowed: dict[str, set[int]] = {rid: set() for rid in resources}
    for index, item in enumerate(raw_resource_windows):
        field = f"resource_windows[{index}]"
        if not isinstance(item, dict):
            errors.append({"field": field, "code": "type", "message": "资源可用时段必须是对象"})
            continue
        rid = str(item.get("resource_id") or "").strip()
        if rid not in resources:
            errors.append({"field": f"{field}.resource_id", "code": "unknown", "message": f"未声明的资源：{rid}"})
            continue
        try:
            start, end = tm.window_bounds(item.get("date"), item.get("start"), item.get("end"))
            if tm.parse_clock(item.get("start"), field=f"{field}.start") == tm.parse_clock(
                item.get("end"), field=f"{field}.end"
            ):
                raise ValueError("资源可用时段起止不能相同")
        except ValueError as exc:
            errors.append({"field": field, "code": "time", "message": str(exc)})
            continue
        cursor = tm.ceil_grid(start, base.grid)
        while cursor + base.grid <= end:
            temp_allowed[rid].add(cursor)
            cursor += base.grid
        resource_windows.append({"resource_id": rid, "start": start, "end": end})
    for rid in resources:
        if resource_allowed[rid] is None and rid in temp_allowed and any(
            item["resource_id"] == rid for item in resource_windows
        ):
            resource_allowed[rid] = temp_allowed[rid]

    # Travel map.
    raw_travel = data.get("travel_times", [])
    if raw_travel is None:
        raw_travel = []
    if not isinstance(raw_travel, list):
        errors.append({"field": "travel_times", "code": "type", "message": "travel_times 必须是数组"})
        raw_travel = []
    travel: dict[tuple[str, str], int] = {}
    for index, item in enumerate(raw_travel):
        field = f"travel_times[{index}]"
        if not isinstance(item, dict):
            errors.append({"field": field, "code": "type", "message": "通勤时间必须是对象"})
            continue
        src = str(item.get("from") or "").strip()
        dst = str(item.get("to") or "").strip()
        if not src or not dst:
            errors.append({"field": field, "code": "value", "message": "通勤时间需要 from 和 to 地点"})
            continue
        try:
            minutes = _parse_int(item.get("minutes"), f"{field}.minutes", minimum=0, maximum=240)
        except ValueError as exc:
            errors.append({"field": f"{field}.minutes", "code": "value", "message": str(exc)})
            continue
        if src == dst and minutes != 0:
            errors.append({"field": f"{field}.minutes", "code": "value", "message": "同一地点之间通勤应为 0"})
            continue
        if (src, dst) in travel:
            errors.append({"field": field, "code": "duplicate", "message": f"通勤地点对重复：{src} → {dst}"})
            continue
        travel[(src, dst)] = minutes
    travel = TravelNetwork(travel)

    # Locked blocks are parsed before splits so durations can be deducted once.
    raw_locked = data.get("locked_blocks", [])
    if raw_locked is None:
        raw_locked = []
    if not isinstance(raw_locked, list):
        errors.append({"field": "locked_blocks", "code": "type", "message": "locked_blocks 必须是数组"})
        raw_locked = []
    locked_by_task: dict[str, list[dict[str, Any]]] = {}
    for index, item in enumerate(raw_locked):
        field = f"locked_blocks[{index}]"
        if not isinstance(item, dict):
            errors.append({"field": field, "code": "type", "message": "锁定块必须是对象"})
            continue
        task_id = str(item.get("task_id") or "").strip()
        if not task_id:
            errors.append({"field": f"{field}.task_id", "code": "required", "message": "锁定块需要 task_id"})
            continue
        try:
            start = tm.parse_aware_iso(item.get("start"), field=f"{field}.start")
            end = tm.parse_aware_iso(item.get("end"), field=f"{field}.end")
        except ValueError as exc:
            errors.append({"field": field, "code": "time", "message": str(exc)})
            continue
        if end <= start:
            errors.append({"field": field, "code": "time", "message": "锁定块结束必须晚于开始"})
            continue
        if start < now:
            errors.append({"field": field, "code": "past", "message": "已开始或已过去的锁定块不在 M2 试排范围；没有移动它"})
            continue
        if end > horizon_end:
            errors.append({"field": field, "code": "outside", "message": "锁定块超出本次七天视窗"})
            continue
        locked_by_task.setdefault(task_id, []).append(
            {"start": start, "end": end, "field": field}
        )
    if errors:
        raise ValidationError(errors)

    raw_by_id = {
        str(task.get("id")): (index, task)
        for index, task in enumerate(raw_tasks)
        if isinstance(task, dict)
    }
    grouped_tasks: list[dict[str, Any]] = []
    split_report: dict[str, Any] = {"split_tasks": [], "truncated_tasks": [], "total_options": 0}
    incomplete_reasons: list[str] = []

    for base_task in base.tasks:
        task = copy.deepcopy(base_task)
        task_id = task["id"]
        raw_task = raw_by_id.get(task_id, (None, {}))[1]
        task["resources"] = []
        task["depends_on"] = []
        task["location"] = None
        task["preferred_start"] = None
        task["virtual"] = bool(raw_task.get("virtual"))
        task["series_key"] = raw_task.get("series_key")
        task["source_task_id"] = raw_task.get("source_task_id")
        try:
            task["resources"] = _resource_list(raw_task.get("resources"), f"task {task_id} resources")
            task["depends_on"] = _resource_list(raw_task.get("depends_on"), f"task {task_id} depends_on")
            location = raw_task.get("location")
            task["location"] = str(location).strip() if isinstance(location, str) and location.strip() else None
            preferred = raw_task.get("preferred_start")
            if isinstance(preferred, str) and preferred.strip():
                task["preferred_start"] = tm.parse_aware_iso(preferred)
        except ValueError as exc:
            raise ValidationError([{"field": f"task {task_id}", "code": "value", "message": str(exc)}]) from exc
        for rid in task["resources"]:
            if rid not in resources:
                raise ValidationError(
                    [{"field": f"task {task_id}.resources", "code": "unknown", "message": f"任务引用了未声明的资源：{rid}"}]
                )

        locked_items = locked_by_task.get(task_id, [])
        locked_jobs: list[dict[str, Any]] = []
        for li, locked in enumerate(locked_items):
            locked_jobs.append(
                {
                    "id": f"locked:{task_id}:{li + 1}",
                    "task_id": task_id,
                    "title": task["title"],
                    "start": locked["start"],
                    "end": locked["end"],
                    "location": task["location"],
                    "resources": list(task["resources"]),
                    "locked": True,
                }
            )

        explicit_split = any(
            key in raw_task
            for key in (
                "estimated_minutes",
                "min_chunk_minutes",
                "max_chunk_minutes",
                "max_chunks",
                "splittable",
            )
        )
        fixed_start = task.get("fixed_start")
        fixed_end = task.get("fixed_end")
        if fixed_start is not None and fixed_end is not None:
            if locked_jobs:
                raise ValidationError(
                    [{"field": f"task {task_id}.locked_blocks", "code": "conflict", "message": "同一任务不能同时是旧固定计划又追加锁定块"}]
                )
            if explicit_split:
                # estimated override was checked above; ignore other split
                # flags on a pinned block but reject attempts to split it.
                if raw_task.get("splittable") not in (None, False) or raw_task.get("max_chunks") not in (None, 1):
                    raise ValidationError(
                        [{"field": f"task {task_id}.splittable", "code": "locked", "message": "固定/锁定的单块任务不可拆分或移动"}]
                    )
            duration = fixed_end - fixed_start
            task["total_minutes"] = duration
            task["remaining_minutes"] = 0
            task["split_spec"] = {"locked": True, "splittable": False}
            task["chunk_options"] = [[]]
            task["locked_jobs"] = [
                {
                    "id": f"locked:{task_id}:legacy",
                    "task_id": task_id,
                    "title": task["title"],
                    "start": fixed_start,
                    "end": fixed_end,
                    "location": task["location"],
                    "resources": list(task["resources"]),
                    "locked": True,
                }
            ]
            grouped_tasks.append(task)
            continue

        locked_duration = sum(job["end"] - job["start"] for job in locked_jobs)
        locked_count = len(locked_jobs)
        legacy_total = task["chunk_minutes"] * task["chunk_count"]
        total = legacy_total
        if explicit_split:
            if "estimated_minutes" in raw_task:
                total = raw_task["estimated_minutes"]
                if total <= 0:
                    # Proxy M1 normalization would already have made this a
                    # missing task, so this is only defensive.
                    raise ValidationError(
                        [{"field": f"task {task_id}.estimated_minutes", "code": "range", "message": "总估时必须大于 0；0 表示未知，不当作零工时"}]
                    )
        if locked_duration > total:
            raise ValidationError(
                [{"field": f"task {task_id}.locked_blocks", "code": "exceeds", "message": f"锁定块合计 {locked_duration} 分钟，超过总估时 {total} 分钟"}]
            )
        remaining = total - locked_duration
        if not explicit_split and not locked_jobs:
            task["total_minutes"] = total
            task["remaining_minutes"] = remaining
            task["split_spec"] = {"legacy": True, "splittable": False, "locked": False}
            task["chunk_options"] = [[task["chunk_minutes"]] * task["chunk_count"]]
            task["locked_jobs"] = []
            grouped_tasks.append(task)
            continue

        # M2 split / lock-aware task.
        defaults_min = max(1, int(task["chunk_minutes"])) if explicit_split else base.grid
        spec_min = raw_task.get("min_chunk_minutes", defaults_min)
        spec_max = raw_task.get("max_chunk_minutes")
        spec_counts = raw_task.get("max_chunks", max(1, int(task["chunk_count"])))
        splittable = bool(raw_task.get("splittable", True))
        try:
            min_chunk = _parse_int(spec_min, f"task {task_id}.min_chunk_minutes", minimum=1, maximum=1440)
            if spec_max is None:
                max_chunk = min(1440, max(min_chunk, remaining if remaining > 0 else min_chunk))
            else:
                max_chunk = _parse_int(spec_max, f"task {task_id}.max_chunk_minutes", minimum=1, maximum=1440)
            max_chunks = _parse_int(spec_counts, f"task {task_id}.max_chunks", minimum=1, maximum=24)
        except ValueError as exc:
            raise ValidationError([{"field": f"task {task_id}", "code": "range", "message": str(exc)}]) from exc
        if min_chunk > max_chunk:
            raise ValidationError(
                [{"field": f"task {task_id}.min_chunk_minutes", "code": "range", "message": "最短段不能大于最长段"}]
            )
        variable_slots = max_chunks - locked_count
        if remaining > 0 and variable_slots < 1:
            raise ValidationError(
                [{"field": f"task {task_id}.max_chunks", "code": "range", "message": f"已锁定 {locked_count} 段，最多段数 {max_chunks} 已没有剩余段位"}]
            )
        max_parts = 1 if not splittable else variable_slots
        if remaining == 0:
            partitions = [tuple()]
            truncated = False
        else:
            if not splittable:
                if remaining > max_chunk:
                    raise ValidationError(
                        [{"field": f"task {task_id}.max_chunk_minutes", "code": "range", "message": f"不可拆任务剩余 {remaining} 分钟，超过最长段 {max_chunk} 分钟"}]
                    )
                if remaining < min_chunk:
                    # A remainder shorter than min_chunk is still the only
                    # single segment; accept it as an indivisible remainder.
                    partitions = [(remaining,)]
                else:
                    partitions = [(remaining,)]
                truncated = False
            else:
                partitions, truncated = _partitions(remaining, min_chunk, max_chunk, max_parts)
                if not partitions:
                    # Allow a sole remaining segment shorter than min_chunk
                    # (last remainder) when it can be one segment.
                    if remaining <= max_chunk and max_parts >= 1:
                        partitions = [(remaining,)]
                    else:
                        raise ValidationError(
                            [
                                {
                                    "field": f"task {task_id}.max_chunks",
                                    "code": "split_impossible",
                                    "message": f"剩余 {remaining} 分钟无法在最短 {min_chunk}/最长 {max_chunk}/最多 {max_parts} 段内拆分",
                                }
                            ]
                        )
        task["total_minutes"] = total
        task["remaining_minutes"] = remaining
        task["split_spec"] = {
            "legacy": False,
            "splittable": splittable,
            "min_chunk_minutes": min_chunk,
            "max_chunk_minutes": max_chunk,
            "max_chunks": max_chunks,
            "locked_chunks": locked_count,
            "variable_max_chunks": max_parts,
            "truncated": truncated,
        }
        task["chunk_options"] = [list(part) for part in partitions]
        task["locked_jobs"] = locked_jobs
        if remaining > 0:
            split_report["split_tasks"].append(task_id)
        split_report["total_options"] += len(partitions)
        if truncated:
            split_report["truncated_tasks"].append(task_id)
            incomplete_reasons.append(f"split_options_truncated:{task_id}")
        grouped_tasks.append(task)

    tasks_by_id = {task["id"]: task for task in grouped_tasks}
    orphan_locks = sorted(set(locked_by_task) - set(tasks_by_id))
    if orphan_locks:
        raise ValidationError(
            [{"field": "locked_blocks", "code": "unknown_task", "message": f"锁定块引用了未纳入/不存在的任务：{orphan_locks[0]}"}]
        )
    # Dependencies: validate target exists, no self/cycle, and compute levels.
    dependency_edges: dict[str, list[str]] = {task["id"]: list(task["depends_on"]) for task in grouped_tasks}
    for task in grouped_tasks:
        clean: list[str] = []
        for dep in task["depends_on"]:
            if dep == task["id"]:
                raise ValidationError([{"field": f"task {task['id']}.depends_on", "code": "cycle", "message": "任务不能依赖自己"}])
            if dep not in tasks_by_id:
                raise ValidationError(
                    [{"field": f"task {task['id']}.depends_on", "code": "unknown", "message": f"依赖的前置任务不在本次已纳入/可排范围内：{dep}"}]
                )
            if dep not in clean:
                clean.append(dep)
        task["depends_on"] = clean
        dependency_edges[task["id"]] = clean
    levels: dict[str, int] = {}
    visiting: set[str] = set()

    def level_of(node: str) -> int:
        if node in levels:
            return levels[node]
        if node in visiting:
            raise ValidationError([{"field": f"task {node}.depends_on", "code": "cycle", "message": "任务依赖存在环，无法确定先后顺序"}])
        visiting.add(node)
        value = 0
        for dep in dependency_edges.get(node, []):
            value = max(value, level_of(dep) + 1)
        visiting.remove(node)
        levels[node] = value
        return value

    for task in grouped_tasks:
        task["dependency_level"] = level_of(task["id"])

    busy = list(base.busy)
    # Validate busy resources and collect fixed resource conflicts.
    for item in busy:
        try:
            item["resources"] = _resource_list(item.get("resources"), f"busy {item.get('id')} resources")
        except ValueError as exc:
            raise ValidationError(
                [{"field": f"busy {item.get('id')}.resources", "code": "value", "message": str(exc)}]
            ) from exc
        for rid in item["resources"]:
            if rid not in resources:
                raise ValidationError(
                    [{"field": f"busy {item.get('id')}.resources", "code": "unknown", "message": f"固定占用引用了未声明的资源：{rid}"}]
                )
    busy = sorted(busy, key=lambda item: (item["start"], item["id"]))

    travel_enabled = bool(
        data.get("travel_enabled")
        or travel
        or any(task.get("location") for task in grouped_tasks)
    )
    fixed_conflicts: list[dict[str, Any]] = []
    for item in locked_conflicts(busy):
        fixed_conflicts.append(item)
    for item in busy:
        for rid in item["resources"]:
            allowed = resource_allowed.get(rid)
            if allowed is None:
                continue
            cells = set()
            cursor = tm.floor_grid(item["start"], base.grid)
            while cursor < item["end"]:
                if cursor + base.grid > item["start"]:
                    cells.add(cursor)
                cursor += base.grid
            if any(cell not in allowed for cell in cells):
                fixed_conflicts.append(
                    {
                        "kind": "resource_unavailable",
                        "resource_id": rid,
                        "resource_name": resources[rid]["name"],
                        "a_id": item["id"],
                        "message": f"固定安排「{item['title']}」需要的资源「{resources[rid]['name']}」在该时段未开放。",
                    }
                )
    # Busy-busy resource overlaps (exclusive resources).
    for index, left in enumerate(busy):
        for right in busy[index + 1 :]:
            shared = sorted(set(left["resources"]) & set(right["resources"]))
            overlap = tm.overlap_minutes(left["start"], left["end"], right["start"], right["end"])
            if shared and overlap > 0:
                fixed_conflicts.append(
                    {
                        "kind": "resource_conflict",
                        "resource_ids": shared,
                        "a_id": left["id"],
                        "b_id": right["id"],
                        "blocking_ids": [left["id"], right["id"]],
                        "overlap_minutes": overlap,
                        "message": f"固定安排「{left['title']}」与「{right['title']}」同时占用资源 {', '.join(shared)}，重叠 {overlap} 分钟。",
                    }
                )
            if travel_enabled:
                travel_conflict = _fixed_travel_conflict(left, right, travel_enabled=True, travel=travel)
                if travel_conflict:
                    fixed_conflicts.append(travel_conflict)

    # Deduplicate fixed conflict records by tuple summary.
    unique_fixed: list[dict[str, Any]] = []
    seen_fixed: set[str] = set()
    for item in fixed_conflicts:
        marker = str((item.get("kind"), item.get("a_id"), item.get("b_id"), item.get("resource_id"), item.get("resource_ids")))
        if marker in seen_fixed:
            continue
        seen_fixed.add(marker)
        unique_fixed.append(item)
    fixed_conflicts = unique_fixed

    warnings: list[str] = []
    if recurrence_report.get("virtual_created"):
        warnings.append(f"已虚拟展开 {recurrence_report['virtual_created']} 个重复实例（只读，不生成正式任务）。")
    for text in recurrence_report.get("warnings") or []:
        warnings.append(str(text))
    warnings.extend(timetable["report"].get("warnings") or [])
    if ics_report:
        warnings.extend(ics_report.get("warnings") or [])
        if ics_report.get("unsupported"):
            warnings.append(f"ICS 有 {len(ics_report['unsupported'])} 条不支持/未确认记录，未导入。")
        if not ics_included and ics_report.get("events"):
            warnings.append("ICS 仅预览，尚未加入本次临时课表。")
    if split_report.get("truncated_tasks"):
        warnings.append("可拆任务的拆分枚举超过安全上限，已标记为未穷尽；不能声称最早/无解。")
    if travel_enabled and any(not task.get("location") for task in grouped_tasks):
        warnings.append("已启用通勤约束，但有任务没有地点；未假设可以瞬移，可能因此排不下。")
    for task in grouped_tasks:
        if task.get("virtual"):
            warnings.append(f"虚拟重复实例「{task['title']}」只存在于本次试算，不写回正式任务。")
            break

    return M2Model(
        raw=data,
        base=base,
        tasks=grouped_tasks,
        busy=busy,
        resources=resources,
        resource_allowed=resource_allowed,
        resource_windows=resource_windows,
        travel=travel,
        travel_enabled=travel_enabled,
        recurrence_report=recurrence_report,
        timetable_report=timetable["report"],
        ics_report=ics_report,
        ics_included=ics_included,
        split_report=split_report,
        fixed_conflicts=fixed_conflicts,
        warnings=warnings,
        incomplete_reasons=incomplete_reasons,
        m2_active=has_m2_features(raw),
    )
