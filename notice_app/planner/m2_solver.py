"""M2 bounded exhaustive solver with resources, travel, splits, locks and candidates."""
from __future__ import annotations

import time as _time
from dataclasses import dataclass
from typing import Any

from .m2_model import M2Model, _travel_required
from . import timeutil as tm

STRATEGIES = ("earliest_finish", "deadline_buffer")
STRATEGY_META = {
    "earliest_finish": {
        "id": "earliest_finish",
        "label": "最早收工",
        "description": "先让今晚最后一段工作最早结束；再按稳定 ID 与起点决胜。",
    },
    "deadline_buffer": {
        "id": "deadline_buffer",
        "label": "先留余量",
        "description": "先最大化最紧任务的提交余量（不把已固定占位当可移动任务），再比较总余量与今晚收工时间。",
    },
}


@dataclass(frozen=True)
class M2SolveOptions:
    max_nodes: int = 200_000
    time_limit_s: float = 1.2


def _blocked_cells(start: int, end: int, grid: int) -> set[int]:
    cells: set[int] = set()
    if end <= start:
        return cells
    cursor = tm.floor_grid(start, grid)
    while cursor < end:
        if cursor + grid > start:
            cells.add(cursor)
        cursor += grid
    return cells


def _window_cells(model: M2Model) -> set[int]:
    cells: set[int] = set()
    for window in model.available:
        cursor = tm.ceil_grid(window["start"], model.grid)
        while cursor + model.grid <= window["end"]:
            cells.add(cursor)
            cursor += model.grid
    return cells


def _candidate(
    *,
    start: int,
    duration: int,
    cells: tuple[int, ...],
    grid: int,
    origin: int,
    resources: list[str] | None = None,
    location: str | None = None,
) -> dict[str, Any]:
    mask = 0
    for cell in cells:
        mask |= 1 << ((cell - origin) // grid)
    reserved = len(cells) * grid
    return {
        "start": start,
        "end": start + duration,
        "grid_start": cells[0],
        "grid_end": cells[-1] + grid,
        "reserved_minutes": reserved,
        "grid_slack_minutes": reserved - duration,
        "cells": cells,
        "mask": mask,
        "location": location,
        "resources": list(resources or []),
    }


def _travel_failure(model, first, second, examples, titles=None):
    """Keep a concrete rejected transition, not an inference from task order."""
    a, b = first.get("location"), second.get("location")
    required, reason = _travel_required(True, model.travel, a, b)
    gap = second["start"] - first["end"]
    if required is not None and gap >= required:
        return None
    kind = "travel_unknown" if required is None else "travel_insufficient"
    old = examples.get(kind)
    if not old or (required is not None and required - gap < old["required"] - old["gap"]):
        examples[kind] = dict(reason=reason or kind, origin=a, destination=b,
                              before=titles[0] if titles else first["title"],
                              after=titles[1] if titles else second["title"],
                              departure=first["end"], arrival=second["start"],
                              required=required, gap=gap)
    return kind


def _busy_travel_failure(model, task, start, end, examples):
    if not model.travel_enabled:
        return None
    if not task.get("location"):
        return "travel_unknown"
    slot = dict(start=start, end=end, title=task["title"], location=task["location"])
    for busy in model.busy:
        first, second = (slot, busy) if end <= busy["start"] else (busy, slot)
        failure = _travel_failure(model, first, second, examples)
        if failure:
            return failure
    return None


def _make_candidates(
    model: M2Model,
    task: dict[str, Any],
    job: dict[str, Any],
    *,
    stop: dict[str, Any] | None,
    origin: int,
    examples: dict,
    cache: dict[tuple[Any, ...], tuple[list[dict[str, Any]], str | None]],
) -> tuple[list[dict[str, Any]], str | None]:
    grid = model.grid
    resource_requirements = list(task.get("resources") or [])
    cache_key = (
        ("locked", task["id"], job.get("locked_uid"))
        if job["locked"]
        else ("variable", task["id"], job["duration"])
    )
    if cache_key in cache:
        return cache[cache_key]

    window_cells = _window_cells(model)
    busy_cells: set[int] = set()
    for busy in model.busy:
        busy_cells |= _blocked_cells(busy["start"], busy["end"], grid)
    stop_cells = _blocked_cells(stop["start"], stop["end"], grid) if stop else set()
    allowed = window_cells - busy_cells - stop_cells
    location = task.get("location")

    def resource_availability_ok(cells: tuple[int, ...]) -> bool:
        for rid in resource_requirements:
            allowed_cells = model.resource_allowed.get(rid)
            if allowed_cells is not None and any(cell not in allowed_cells for cell in cells):
                return False
        return True

    options: list[dict[str, Any]] = []
    reason: str | None = None
    if job["locked"]:
        start = int(job["start"])
        end = int(job["end"])
        if start < model.now:
            cache[cache_key] = ([], "locked_in_past")
            return cache[cache_key]
        if end > task["effective_deadline"]:
            cache[cache_key] = ([], "locked_after_deadline")
            return cache[cache_key]
        cells = _blocked_cells(start, end, grid)
        blocked_by_busy = any(cell in busy_cells for cell in cells)
        blocked_by_stop = any(cell in stop_cells for cell in cells)
        if blocked_by_busy or blocked_by_stop:
            cache[cache_key] = ([], "locked_collision")
            return cache[cache_key]
        if not resource_availability_ok(tuple(sorted(cells))):
            cache[cache_key] = ([], "resource_unavailable")
            return cache[cache_key]
        failure = _busy_travel_failure(model, task, start, end, examples)
        if failure:
            cache[cache_key] = ([], failure)
            return cache[cache_key]
        options.append(
            _candidate(
                start=start,
                duration=end - start,
                cells=tuple(sorted(cells)),
                grid=grid,
                origin=origin,
                resources=resource_requirements,
                location=location,
            )
        )
        cache[cache_key] = (options, None)
        return cache[cache_key]

    duration = int(job["duration"])
    required_cells = (duration + grid - 1) // grid
    lower = tm.ceil_grid(model.now, grid)
    if task.get("release_at") is not None:
        lower = max(lower, tm.ceil_grid(task["release_at"], grid))
    upper = tm.floor_grid(task["effective_deadline"], grid)
    grid_candidates = 0
    blocked_by_resource = 0
    blocked_by_travel = 0
    missing_travel = False
    for start in sorted(allowed):
        if start < lower or start + required_cells * grid > upper:
            continue
        cells = tuple(start + i * grid for i in range(required_cells))
        if any(cell not in allowed for cell in cells):
            continue
        grid_candidates += 1
        if not resource_availability_ok(cells):
            blocked_by_resource += 1
            continue
        failure = _busy_travel_failure(model, task, start, start + duration, examples)
        if failure:
            missing_travel |= failure == "travel_unknown"
            blocked_by_travel += 1
            continue
        options.append(
            _candidate(
                start=start,
                duration=duration,
                cells=cells,
                grid=grid,
                origin=origin,
                resources=resource_requirements,
                location=location,
            )
        )
    if not options:
        if blocked_by_travel and blocked_by_travel + blocked_by_resource == grid_candidates:
            reason = "travel_unknown" if missing_travel else "travel_insufficient"
        elif grid_candidates and blocked_by_resource == grid_candidates:
            reason = "resource_unavailable"
        else:
            reason = None
    cache[cache_key] = (options, reason if not options else None)
    return cache[cache_key]


def _task_variants(
    model: M2Model,
    task: dict[str, Any],
    *,
    stop: dict[str, Any] | None,
    origin: int,
    examples: dict,
    candidate_cache: dict[tuple[Any, ...], tuple[list[dict[str, Any]], str | None]],
) -> tuple[list[dict[str, Any]], str | None]:
    fixed_jobs = []
    for index, fixed in enumerate(task.get("locked_jobs") or []):
        fixed_jobs.append(
            {
                "task_id": task["id"],
                "locked": True,
                "locked_uid": fixed.get("id") or f"locked:{task['id']}:{index}",
                "duration": fixed["end"] - fixed["start"],
                "start": fixed["start"],
                "end": fixed["end"],
                "job_index": index,
            }
        )
    variants: list[dict[str, Any]] = []
    variant_reasons: list[str | None] = []
    for variant_index, chunks in enumerate(task.get("chunk_options") or [[]]):
        jobs: list[dict[str, Any]] = [dict(item) for item in fixed_jobs]
        for chunk_index, duration in enumerate(chunks):
            jobs.append(
                {
                    "task_id": task["id"],
                    "locked": False,
                    "locked_uid": None,
                    "duration": int(duration),
                    "start": None,
                    "end": None,
                    "job_index": chunk_index,
                }
            )
        job_candidates: list[list[dict[str, Any]]] = []
        good = True
        variant_reason: str | None = None
        for job in jobs:
            options, why = _make_candidates(
                model,
                task,
                job,
                stop=stop,
                origin=origin,
                cache=candidate_cache,
                examples=examples,
            )
            if not options:
                good = False
                variant_reason = why
                break
            job_candidates.append(options)
        if not good:
            variant_reasons.append(variant_reason)
            continue
        # Within a task, try the most constrained job first.
        order = sorted(range(len(jobs)), key=lambda i: (len(job_candidates[i]), jobs[i]["locked"], jobs[i]["job_index"]))
        jobs = [jobs[i] for i in order]
        job_candidates = [job_candidates[i] for i in order]
        variants.append(
            {
                "variant_index": variant_index,
                "chunks": list(chunks),
                "jobs": jobs,
                "job_candidates": job_candidates,
                "cost": sum(len(item) for item in job_candidates),
                "signature": tuple(
                    (job["locked"], int(job["duration"]), job["job_index"]) for job in jobs
                ),
            }
        )
    variants.sort(key=lambda item: (item["cost"], len(item["jobs"]), item["signature"]))
    reason: str | None = None
    if not variants:
        reason_set = set(variant_reasons)
        if len(reason_set) == 1 and None not in reason_set:
            reason = next(iter(reason_set))
    return variants, reason


def _block_from_record(
    task: dict[str, Any],
    job: dict[str, Any],
    candidate: dict[str, Any],
    segment: int,
    task_block_count: int,
) -> dict[str, Any]:
    source_refs = list(task.get("evidence_refs") or [])
    if not source_refs and task.get("evidence"):
        source_refs = [{"kind": "evidence", "text": task["evidence"]}]
    return {
        "block_id": f"{task['id']}:{segment}",
        "task_id": task["id"],
        "step_id": f"{task['id']}#{segment}",
        "segment": segment,
        "segment_count": task_block_count,
        "title": task["title"],
        "start": tm.iso_text(candidate["start"]),
        "end": tm.iso_text(candidate["end"]),
        "grid_start": tm.iso_text(candidate["grid_start"]),
        "grid_end": tm.iso_text(candidate["grid_end"]),
        "start_minute": candidate["start"],
        "end_minute": candidate["end"],
        "kind": "work",
        "locked": bool(job["locked"]),
        "real_minutes": int(job["duration"]),
        "reserved_minutes": candidate["reserved_minutes"],
        "grid_slack_minutes": candidate["grid_slack_minutes"],
        "source_refs": source_refs,
        "location": candidate.get("location"),
        "resources": list(candidate.get("resources") or []),
        "virtual": bool(task.get("virtual")),
    }


def _empty_result(
    strategy: str,
    status: str,
    proof: str,
    *,
    stats: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    result = {
        "status": status,
        "proof": proof,
        "optimal": False,
        "strategy": strategy,
        "finish": None,
        "finish_minutes": None,
        "finish_local": None,
        "blocks": [],
        "task_choices": {},
        "metrics": {},
        "stats": stats
        or {
            "nodes": 0,
            "backtracks": 0,
            "conflict_skips": 0,
            "exhausted": proof == "exhaustive_grid",
            "truncated": proof == "timeout",
            "lower_bound_reached": proof == "lower_bound",
            "model_complete": not proof.startswith("model_truncated"),
            "lower_bound": False,
        },
        "stop": extra.pop("stop", None),
        "unplaced": [],
    }
    result.update(extra)
    return result


def solve_m2(
    model: M2Model,
    *,
    strategy: str = "earliest_finish",
    stop: dict[str, Any] | None = None,
    options: M2SolveOptions | None = None,
) -> dict[str, Any]:
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown M2 strategy: {strategy}")
    options = options or M2SolveOptions()
    started = _time.monotonic()
    grid = model.grid
    target_day = tm.local_date(model.now)
    min_finish = tm.ceil_grid(model.now, grid)

    if model.fixed_conflicts:
        return _empty_result(
            strategy,
            "infeasible",
            "fixed_conflict",
            locked_conflicts=model.fixed_conflicts,
            fixed_conflicts=model.fixed_conflicts,
            stop=stop,
            stats={
                "nodes": 0,
                "backtracks": 0,
                "conflict_skips": 0,
                "exhausted": True,
                "truncated": False,
                "lower_bound_reached": False,
                "model_complete": not bool(model.incomplete_reasons),
                "lower_bound": False,
            },
        )

    # Shared origin for compact bit masks.
    origins = list(_window_cells(model))
    for task in model.tasks:
        for fixed in task.get("locked_jobs") or []:
            origins.append(tm.floor_grid(fixed["start"], grid))
    if stop:
        origins.extend(_blocked_cells(stop["start"], stop["end"], grid))
    origin = min(origins) if origins else 0
    candidate_cache: dict[tuple[Any, ...], tuple[list[dict[str, Any]], str | None]] = {}
    search_groups: list[dict[str, Any]] = []
    blocked_tasks: list[dict[str, Any]] = []
    models_incomplete = bool(model.incomplete_reasons)

    for task in model.tasks:
        examples = {}
        variants, reason = _task_variants(
            model,
            task,
            stop=stop,
            origin=origin,
            candidate_cache=candidate_cache,
            examples=examples,
        )
        if not variants:
            blocked_tasks.append(
                {
                    "task_id": task["id"],
                    "title": task["title"],
                    "reason": reason or "no_legal_grid_start",
                    **({"travel": examples[reason]} if reason in examples else {}),
                }
            )
            continue
        search_groups.append(
            {
                "task": task,
                "variants": variants,
                "min_cost": min(variant["cost"] for variant in variants),
                "deps": list(task.get("depends_on") or []),
            }
        )

    stats_base = {
        "tasks": len(model.tasks),
        "jobs": sum(len(variant["jobs"]) for group in search_groups for variant in group["variants"][:1]),
        "candidates": sum(item["cost"] for group in search_groups for item in group["variants"]),
        "model_complete": not models_incomplete,
        "lower_bound": False,
    }
    if blocked_tasks:
        proof = "model_truncated" if models_incomplete else "exhaustive_grid"
        status = "unknown" if models_incomplete else "infeasible"
        return _empty_result(
            strategy,
            status,
            proof,
            stats={
                **stats_base,
                "nodes": 0,
                "backtracks": 0,
                "conflict_skips": 0,
                "exhausted": not models_incomplete,
                "truncated": False,
                "lower_bound_reached": False,
            },
            blocked_tasks=blocked_tasks,
            unplaced=blocked_tasks if status == "infeasible" else [],
            stop=stop,
        )

    search_groups.sort(
        key=lambda group: (
            int(group["task"].get("dependency_level", 0)),
            group["min_cost"],
            group["task"]["effective_deadline"],
            -int(group["task"].get("chunk_minutes", 15)),
            group["task"]["id"],
        )
    )
    search_order = search_groups
    nodes = 0
    backtracks = 0
    conflict_skips = 0
    timed_out = False
    lower_bound_reached = False
    best: dict[str, Any] | None = None
    best_key: tuple[Any, ...] | None = None
    placed_records: list[tuple[tuple[Any, ...], dict[str, Any], dict[str, Any]]] = []
    resource_use: dict[str, int] = {rid: 0 for rid in model.resources}
    task_ends: dict[str, int] = {}

    pair_examples = {}
    task_titles = {t["id"]:t["title"] for t in model.tasks}

    def travel_ok(candidate, task):
        if not model.travel_enabled:
            return True
        for _, job, other in placed_records:
            first, second = (candidate, other) if candidate["end"] <= other["start"] else (other, candidate)
            if first["end"] > second["start"]:
                return False
            titles = (task["title"], task_titles[job["task_id"]])
            if first is other:
                titles = titles[::-1]
            if _travel_failure(model, first, second, pair_examples, titles):
                return False
        return True

    def evaluate_leaf(partial_finish: int) -> tuple[tuple[Any, ...], dict[str, Any]]:
        completion: dict[str, int] = {}
        canonical: list[tuple[Any, ...]] = []
        for key, job, candidate in placed_records:
            task_id = job["task_id"]
            completion[task_id] = max(completion.get(task_id, candidate["end"]), candidate["end"])
            canonical.append(
                (task_id, 1 if job["locked"] else 0, int(job["job_index"]), candidate["start"], int(job["duration"]))
            )
        canonical_tuple = tuple(sorted(canonical))
        finish = max(min_finish, partial_finish)
        slacks: dict[str, int] = {}
        for task in model.tasks:
            if task.get("pinned_window"):
                continue
            end = completion.get(task["id"], task["effective_deadline"])
            slacks[task["id"]] = int(task["effective_deadline"] - end)
        min_slack = min(slacks.values()) if slacks else 0
        total_slack = sum(slacks.values())
        if strategy == "earliest_finish":
            key: tuple[Any, ...] = (finish, canonical_tuple)
        else:
            key = (-min_slack, -total_slack, finish, canonical_tuple)
        record = {
            "finish": finish,
            "records": list(placed_records),
            "completion": dict(completion),
            "slacks": slacks,
            "min_slack": min_slack,
            "total_slack": total_slack,
            "key": key,
        }
        return key, record

    def assign_jobs(
        group: dict[str, Any],
        variant: dict[str, Any],
        depth: int,
        group_index: int,
        occupied: int,
        deps_min_start: int | None,
        partial_finish: int,
        resource_masks: dict[str, int],
        task_end_so_far: int | None,
    ) -> bool:
        """Return True when the search should unwind (budget or lower bound)."""
        nonlocal nodes, backtracks, conflict_skips, timed_out, lower_bound_reached
        if timed_out or lower_bound_reached:
            return True
        if nodes >= options.max_nodes:
            timed_out = True
            return True
        if options.time_limit_s <= 0 or _time.monotonic() - started >= options.time_limit_s:
            timed_out = True
            return True
        nodes += 1
        if depth == len(variant["jobs"]):
            task = group["task"]
            task_ends[task["id"]] = task_end_so_far if task_end_so_far is not None else 0
            # A simple bound for buffer-first: an already completed task with
            # lower slack than the best minimum slack can never win.
            prune = False
            if best_key is not None and strategy == "deadline_buffer":
                for other in search_order[: group_index + 1]:
                    t = other["task"]
                    if t.get("pinned_window"):
                        continue
                    end = task_ends[t["id"]]
                    if int(t["effective_deadline"] - end) < -best_key[0]:
                        prune = True
                        break
            if not prune:
                dfs_task(group_index + 1, occupied, partial_finish, resource_masks)
            task_ends.pop(task["id"], None)
            return timed_out or lower_bound_reached

        job = variant["jobs"][depth]
        candidates = variant["job_candidates"][depth]
        task = group["task"]
        task_id = task["id"]
        for candidate in candidates:
            if timed_out or lower_bound_reached:
                return True
            if candidate["mask"] & occupied:
                conflict_skips += 1
                continue
            if any(candidate["mask"] & resource_masks.get(rid, 0) for rid in task["resources"]):
                conflict_skips += 1
                continue
            if deps_min_start is not None and candidate["start"] < deps_min_start:
                conflict_skips += 1
                continue
            if not travel_ok(candidate, task):
                conflict_skips += 1
                continue
            is_tonight = tm.local_date(candidate["start"]) == target_day
            next_finish = max(partial_finish, candidate["end"]) if is_tonight else partial_finish
            if (
                best_key is not None
                and strategy == "earliest_finish"
                and next_finish > best_key[0]
            ):
                continue
            key = (task_id, 1 if job["locked"] else 0, int(job["job_index"]))
            placed_records.append((key, job, candidate))
            next_task_end = candidate["end"] if task_end_so_far is None else max(task_end_so_far, candidate["end"])
            changed_resources: list[tuple[str, int]] = []
            for rid in task["resources"]:
                old = resource_masks.get(rid, 0)
                resource_masks[rid] = old | candidate["mask"]
                changed_resources.append((rid, old))
            should_unwind = assign_jobs(
                group,
                variant,
                depth + 1,
                group_index,
                occupied | candidate["mask"],
                deps_min_start,
                next_finish,
                resource_masks,
                next_task_end,
            )
            for rid, old in changed_resources:
                resource_masks[rid] = old
            placed_records.pop()
            if should_unwind:
                return True
            if not timed_out:
                backtracks += 1
        return False

    def dfs_task(index: int, occupied: int, partial_finish: int, resource_masks: dict[str, int]) -> None:
        nonlocal timed_out, lower_bound_reached, best, best_key, backtracks
        if timed_out or lower_bound_reached:
            return
        if index == len(search_order):
            key, record = evaluate_leaf(partial_finish)
            if best_key is None or key < best_key:
                best_key = key
                best = record
                if strategy == "earliest_finish" and record["finish"] == min_finish and search_order:
                    lower_bound_reached = True
            return
        group = search_order[index]
        deps_min_start: int | None = None
        for dep in group["deps"]:
            dep_end = task_ends.get(dep)
            if dep_end is not None:
                deps_min_start = dep_end if deps_min_start is None else max(deps_min_start, dep_end)
        task = group["task"]
        for variant in group["variants"]:
            if lower_bound_reached or timed_out:
                return
            should_unwind = assign_jobs(
                group,
                variant,
                0,
                index,
                occupied,
                deps_min_start,
                partial_finish,
                resource_masks,
                None,
            )
            if should_unwind:
                return
            if not timed_out:
                backtracks += 1

    dfs_task(0, 0, 0, resource_use)

    stats = {
        **stats_base,
        "nodes": nodes,
        "backtracks": backtracks,
        "conflict_skips": conflict_skips,
        "exhausted": not timed_out and not lower_bound_reached,
        "truncated": timed_out,
        "lower_bound_reached": lower_bound_reached,
        "model_complete": not models_incomplete,
        "lower_bound": lower_bound_reached,
    }

    if best is not None:
        if timed_out:
            proof = "timeout"
            optimal = False
        elif lower_bound_reached:
            proof = "lower_bound"
            optimal = True
        elif models_incomplete:
            proof = "model_truncated"
            optimal = False
        else:
            proof = "exhaustive_grid"
            optimal = True
        task_by_id = {task["id"]: task for task in model.tasks}
        by_task: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
        for _, job, candidate in best["records"]:
            by_task.setdefault(job["task_id"], []).append((job, candidate))
        blocks: list[dict[str, Any]] = []
        task_choices: dict[str, dict[str, Any]] = {}
        for task in model.tasks:
            records = by_task.get(task["id"], [])
            records.sort(
                key=lambda pair: (
                    pair[1]["start"],
                    0 if pair[0]["locked"] else 1,
                    int(pair[0]["job_index"]),
                )
            )
            count = len(records)
            for segment, (job, candidate) in enumerate(records, start=1):
                blocks.append(_block_from_record(task, job, candidate, segment, count))
            task_choices[task["id"]] = {
                "chunk_minutes": [int(job["duration"]) for job, _ in records],
                "chunk_count": count,
                "locked_count": sum(1 for job, _ in records if job["locked"]),
                "total_minutes": task["total_minutes"],
                "remaining_minutes": task["remaining_minutes"],
            }
        blocks.sort(key=lambda block: (block["start_minute"], block["task_id"], block["segment"]))
        finish_minutes = int(best["finish"])
        slacks = {task_id: int(value) for task_id, value in best["slacks"].items()}
        resource_usage: dict[str, int] = {}
        for rid in model.resources:
            cells = set()
            for _, _job, candidate in best["records"]:
                if rid in (candidate.get("resources") or []):
                    cells.update(candidate["cells"])
            resource_usage[rid] = len(cells) * grid
        metrics = {
            "strategy": strategy,
            "tonight_finish_minutes": finish_minutes,
            "min_buffer_minutes": int(best["min_slack"]),
            "total_buffer_minutes": int(best["total_slack"]),
            "task_buffers": slacks,
            "chunk_count": sum(len(item["chunk_minutes"]) for item in task_choices.values()),
            "locked_chunks": sum(item["locked_count"] for item in task_choices.values()),
            "resource_usage_minutes": resource_usage,
        }
        return {
            "status": "feasible",
            "proof": proof,
            "optimal": optimal,
            "strategy": strategy,
            "finish": tm.iso_text(finish_minutes),
            "finish_minutes": finish_minutes,
            "finish_local": tm.local_clock_text(finish_minutes),
            "blocks": blocks,
            "task_choices": task_choices,
            "metrics": metrics,
            "stats": stats,
            "stop": dict(stop) if stop else None,
            "unplaced": [],
        }

    if timed_out:
        return _empty_result(
            strategy,
            "unknown",
            "timeout",
            stats=stats,
            stop=stop,
        )
    if models_incomplete:
        return _empty_result(
            strategy,
            "unknown",
            "model_truncated",
            stats=stats,
            stop=stop,
        )
    return _empty_result(
        strategy,
        "infeasible",
        "exhaustive_grid",
        stats=stats,
        stop=stop,
        travel_examples=pair_examples,
        unplaced=[
            {"task_id": task["id"], "title": task["title"], "reason": "no_conflict_free_assignment"}
            for task in model.tasks
        ],
    )
