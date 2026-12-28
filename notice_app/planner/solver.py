"""Small, explainable exhaustive grid solver (Python standard library only).

The search is complete unless a caller-supplied node/time budget is exhausted.
It never guesses feasibility from a greedy pass: every job keeps all legal
grid starts, and backtracking removes a candidate that conflicts with an
already placed one.  A proven ``infeasible`` or ``optimal`` result is only
returned after the exhaustive search finished.
"""
from __future__ import annotations

import time as _time
from dataclasses import dataclass
from typing import Any

from .constraints import busy_grid_mask, locked_conflicts
from .input import NormalizedInput
from . import timeutil as tm


@dataclass(frozen=True)
class SolveOptions:
    """Deterministic node budget plus a wall-clock safety cap."""

    max_nodes: int = 200_000
    time_limit_s: float = 1.5


def _blocked_cells(start: int, end: int, grid: int) -> set[int]:
    """Every grid cell intersecting a real interval."""
    if end <= start:
        return set()
    cells: set[int] = set()
    cursor = tm.floor_grid(start, grid)
    while cursor < end:
        if cursor + grid > start:
            cells.add(cursor)
        cursor += grid
    return cells


def _candidate(
    start: int,
    real_minutes: int,
    grid: int,
    origin: int,
    cells: tuple[int, ...],
) -> dict[str, Any]:
    mask = 0
    for cell in cells:
        bit = (cell - origin) // grid
        mask |= 1 << bit
    reserved_minutes = len(cells) * grid
    return {
        "start": start,
        "end": start + real_minutes,
        "grid_start": cells[0],
        "grid_end": cells[-1] + grid,
        "reserved_minutes": reserved_minutes,
        "grid_slack_minutes": reserved_minutes - real_minutes,
        "cells": cells,
        "mask": mask,
    }


def _make_candidates(
    normalized: NormalizedInput,
    stop: dict[str, Any] | None,
) -> tuple[dict[tuple[str, int], list[dict[str, Any]]], set[int], set[int]]:
    grid = normalized.grid
    busy_cells = busy_grid_mask(normalized.busy, grid)
    stop_cells = _blocked_cells(stop["start"], stop["end"], grid) if stop else set()
    blocked_cells = busy_cells | stop_cells

    # A compact bit domain is anchored at the earliest cell relevant to any
    # candidate.  Absolute minutes remain the source of truth everywhere.
    window_cells: set[int] = set()
    for window in normalized.available:
        cursor = tm.ceil_grid(window["start"], grid)
        while cursor + grid <= window["end"]:
            window_cells.add(cursor)
            cursor += grid
    allowed = window_cells - blocked_cells

    origins: list[int] = []
    for cell in window_cells:
        origins.append(cell)
    for task in normalized.tasks:
        if task.get("fixed_start") is not None:
            origins.append(tm.floor_grid(task["fixed_start"], grid))
    if stop:
        origins.extend(stop_cells)
    origin = min(origins) if origins else 0

    candidates: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for task in normalized.tasks:
        for index in range(task["chunk_count"]):
            key = (task["id"], index)
            options: list[dict[str, Any]] = []
            if task.get("fixed_start") is not None:
                start = task["fixed_start"]
                end = task["fixed_end"]
                if start >= normalized.now and end <= task["effective_deadline"]:
                    cells: list[int] = []
                    cursor = tm.floor_grid(start, grid)
                    while cursor < end:
                        cells.append(cursor)
                        cursor += grid
                    cells_tuple = tuple(cells)
                    if not any(cell in blocked_cells for cell in cells_tuple):
                        options.append(
                            _candidate(start, end - start, grid, origin, cells_tuple)
                        )
            else:
                required_cells = (task["chunk_minutes"] + grid - 1) // grid
                lower = tm.ceil_grid(normalized.now, grid)
                if task.get("release_at") is not None:
                    lower = max(lower, tm.ceil_grid(task["release_at"], grid))
                upper = tm.floor_grid(task["effective_deadline"], grid)
                if required_cells > 0:
                    for start in sorted(allowed):
                        if start < lower or start + required_cells * grid > upper:
                            continue
                        cells_tuple = tuple(start + offset * grid for offset in range(required_cells))
                        if any(cell not in allowed for cell in cells_tuple):
                            continue
                        options.append(
                            _candidate(start, task["chunk_minutes"], grid, origin, cells_tuple)
                        )
            candidates[key] = options
    return candidates, busy_cells, stop_cells


def _block(
    task: dict[str, Any], index: int, candidate: dict[str, Any]
) -> dict[str, Any]:
    source_refs = list(task.get("evidence_refs") or [])
    if not source_refs and task.get("evidence"):
        source_refs = [{"kind": "evidence", "text": task["evidence"]}]
    return {
        "block_id": f"{task['id']}:{index + 1}",
        "task_id": task["id"],
        "step_id": f"{task['id']}#{index + 1}",
        "segment": index + 1,
        "title": task["title"],
        "start": tm.iso_text(candidate["start"]),
        "end": tm.iso_text(candidate["end"]),
        "grid_start": tm.iso_text(candidate["grid_start"]),
        "grid_end": tm.iso_text(candidate["grid_end"]),
        "start_minute": candidate["start"],
        "end_minute": candidate["end"],
        "kind": "work",
        "locked": bool(task.get("fixed_start") is not None),
        "real_minutes": task["chunk_minutes"],
        "reserved_minutes": candidate["reserved_minutes"],
        "grid_slack_minutes": candidate["grid_slack_minutes"],
        "source_refs": source_refs,
    }


def solve(
    normalized: NormalizedInput,
    *,
    stop: dict[str, Any] | None = None,
    options: SolveOptions | None = None,
) -> dict[str, Any]:
    """Find the earliest possible finish, proving it on the 15-minute grid.

    ``stop`` is an optional resolved stop-work interval ``{start, end, ...}``:
    no grid cell intersected by that interval on the target day may hold new
    work.  Equivalently, tonight's work must end at or before the stop time.
    """
    options = options or SolveOptions()
    started = _time.monotonic()
    grid = normalized.grid
    target_day = tm.local_date(normalized.now)
    min_finish = tm.ceil_grid(normalized.now, grid)
    candidates, _, _ = _make_candidates(normalized, stop)

    jobs: list[dict[str, Any]] = []
    for task in normalized.tasks:
        for index in range(task["chunk_count"]):
            key = (task["id"], index)
            # Try non-tonight placements first: they find the "can rest now"
            # lower bound quickly when deadlines allow, after which branches
            # that add work tonight are safely pruned by the bound.
            ordered_options = sorted(
                candidates.get(key, []),
                key=lambda c: (tm.local_date(c["start"]) == target_day, c["start"]),
            )
            jobs.append(
                {
                    "key": key,
                    "task": task,
                    "index": index,
                    "options": ordered_options,
                }
            )
    canonical_keys = sorted(job["key"] for job in jobs)

    def _empty_result(status: str, proof: str, **extra: Any) -> dict[str, Any]:
        result: dict[str, Any] = {
            "status": status,
            "proof": proof,
            "optimal": bool(extra.pop("optimal", False)),
            "finish": None,
            "finish_minutes": None,
            "finish_local": None,
            "blocks": [],
            "stats": {
                "nodes": 0,
                "backtracks": 0,
                "conflict_skips": 0,
                "exhausted": proof == "exhaustive_grid",
                "truncated": proof == "timeout",
                "jobs": len(jobs),
                "candidates": sum(len(job["options"]) for job in jobs),
            },
            "stop": dict(stop) if stop else None,
        }
        result.update(extra)
        return result

    locked = locked_conflicts(normalized.busy)
    if locked:
        result = _empty_result("infeasible", "fixed_conflict", optimal=False)
        result["locked_conflicts"] = locked
        return result

    if jobs and any(not job["options"] for job in jobs):
        dead = [
            {
                "task_id": job["task"]["id"],
                "segment": job["index"] + 1,
                "title": job["task"]["title"],
                "reason": "no_legal_grid_start",
            }
            for job in jobs
            if not job["options"]
        ]
        result = _empty_result("infeasible", "exhaustive_grid", optimal=False)
        result["unplaced"] = dead
        return result

    # Search order: fewest candidates, earliest effective deadline, larger
    # indivisible chunk first.  This is only a heuristic; completeness does
    # not depend on it because every branch is retained.
    search_order = sorted(
        jobs,
        key=lambda job: (
            len(job["options"]),
            job["task"]["effective_deadline"],
            -job["task"]["chunk_minutes"],
            job["task"]["id"],
            job["index"],
        ),
    )

    nodes = 0
    backtracks = 0
    conflict_skips = 0
    timed_out = False
    lower_bound_reached = False
    best: dict[str, Any] | None = None
    best_key: tuple[Any, ...] | None = None
    placed: dict[tuple[str, int], dict[str, Any]] = {}

    def dfs(depth: int, occupied: int, partial_finish: int) -> None:
        nonlocal nodes, timed_out, lower_bound_reached, backtracks, conflict_skips, best, best_key
        if timed_out or lower_bound_reached:
            return
        if nodes >= options.max_nodes:
            timed_out = True
            return
        if options.time_limit_s <= 0 or _time.monotonic() - started >= options.time_limit_s:
            timed_out = True
            return
        nodes += 1
        if depth == len(search_order):
            finish = max(min_finish, partial_finish)
            key = (finish, tuple(placed[k]["start"] for k in canonical_keys))
            if best_key is None or key < best_key:
                best_key = key
                best = {
                    "finish": finish,
                    "placed": dict(placed),
                }
                # No schedule can finish before the "can start now" lower
                # bound.  Reaching it proves finish optimal without exploring
                # the remaining worse branches.
                if finish == min_finish and search_order:
                    lower_bound_reached = True
            return
        job = search_order[depth]
        task = job["task"]
        for candidate in job["options"]:
            if timed_out or lower_bound_reached:
                return
            if candidate["mask"] & occupied:
                conflict_skips += 1
                continue
            is_tonight = tm.local_date(candidate["start"]) == target_day
            next_finish = max(partial_finish, candidate["end"]) if is_tonight else partial_finish
            if best_key is not None and next_finish > best_key[0]:
                continue
            placed[job["key"]] = candidate
            dfs(depth + 1, occupied | candidate["mask"], next_finish)
            placed.pop(job["key"], None)
            if not timed_out and not lower_bound_reached:
                backtracks += 1
            else:
                return

    dfs(0, 0, 0)

    stats = {
        "nodes": nodes,
        "backtracks": backtracks,
        "conflict_skips": conflict_skips,
        "exhausted": not timed_out and not lower_bound_reached,
        "truncated": timed_out,
        "lower_bound_reached": lower_bound_reached,
        "jobs": len(jobs),
        "candidates": sum(len(job["options"]) for job in jobs),
    }
    if best is not None:
        blocks: list[dict[str, Any]] = []
        for job in jobs:
            task = job["task"]
            candidate = best["placed"][job["key"]]
            block = _block(task, job["index"], candidate)
            blocks.append(block)
        blocks.sort(key=lambda block: (block["start_minute"], block["task_id"], block["segment"]))
        finish_minutes = best["finish"]
        return {
            "status": "feasible",
            "proof": (
                "timeout"
                if timed_out
                else "lower_bound"
                if lower_bound_reached
                else "exhaustive_grid"
            ),
            "optimal": not timed_out,
            "finish": tm.iso_text(finish_minutes),
            "finish_minutes": finish_minutes,
            "finish_local": tm.local_clock_text(finish_minutes),
            "blocks": blocks,
            "stats": stats,
            "stop": dict(stop) if stop else None,
            "unplaced": [],
        }

    if timed_out:
        result = _empty_result("unknown", "timeout", optimal=False)
        result["stats"] = stats
        return result
    return _empty_result("infeasible", "exhaustive_grid", optimal=False) | {
        "stats": stats,
        "unplaced": [
            {
                "task_id": job["task"]["id"],
                "segment": job["index"] + 1,
                "title": job["task"]["title"],
                "reason": "no_conflict_free_assignment",
            }
            for job in jobs
        ],
    }
