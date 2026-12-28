"""Conflict witnesses, verified repairs, and human-readable explanations.

Every statement exposed here comes from a re-solve or from the normalized
input.  Repairs are only advertised after a fresh constrained solve succeeds.
"""
from __future__ import annotations

import time as _time
from dataclasses import replace
from datetime import date
from typing import Any

from .constraints import locked_conflicts
from .input import NormalizedInput
from .solver import SolveOptions, solve
from . import timeutil as tm

DEFAULT_DIAGNOSTIC_OPTIONS = SolveOptions(max_nodes=50_000, time_limit_s=0.35)


def make_stop_constraint(stop_day: date | str, at: str) -> dict[str, Any]:
    if isinstance(stop_day, str):
        stop_day = tm.parse_local_date(stop_day, field="stop.date")
    clock = tm.parse_clock(at, field="stop")
    start = tm.local_minute(stop_day, clock)
    return {
        "date": stop_day.isoformat(),
        "at": tm.clock_text(clock),
        "start": start,
        "end": tm.next_midnight(start),
        "stop_at": tm.iso_text(start),
    }


def _task_fixed_window(task: dict[str, Any]) -> tuple[int, int] | None:
    if task.get("fixed_start") is not None:
        return task["fixed_start"], task["fixed_end"]
    if task.get("pinned_window") and task.get("release_at") is not None:
        return task["release_at"], task["release_at"] + task["chunk_minutes"]
    return None


def _all_locked_conflicts(normalized: NormalizedInput) -> list[dict[str, Any]]:
    conflicts = locked_conflicts(normalized.busy)
    fixed_tasks: list[tuple[str, str, int, int]] = []
    for task in normalized.tasks:
        window = _task_fixed_window(task)
        if window is not None:
            fixed_tasks.append((task["id"], task["title"], window[0], window[1]))
    for task_id, title, start, end in fixed_tasks:
        for busy in normalized.busy:
            overlap = tm.overlap_minutes(start, end, busy["start"], busy["end"])
            if overlap > 0:
                conflicts.append(
                    {
                        "kind": "locked_overlap",
                        "title": f"固定事项「{title}」与「{busy['title']}」相撞",
                        "a_id": task_id,
                        "a_title": title,
                        "b_id": busy["id"],
                        "b_title": busy["title"],
                        "blocking_ids": sorted([task_id, busy["id"]]),
                        "overlap_minutes": overlap,
                        "overlap_start": tm.iso_text(max(start, busy["start"])),
                        "overlap_end": tm.iso_text(min(end, busy["end"])),
                        "message": f"固定事项「{title}」与「{busy['title']}」重叠 {overlap} 分钟。",
                    }
                )
    for index, left in enumerate(fixed_tasks):
        for right in fixed_tasks[index + 1 :]:
            overlap = tm.overlap_minutes(left[2], left[3], right[2], right[3])
            if overlap > 0:
                conflicts.append(
                    {
                        "kind": "locked_overlap",
                        "title": f"固定事项「{left[1]}」与「{right[1]}」相撞",
                        "a_id": left[0],
                        "a_title": left[1],
                        "b_id": right[0],
                        "b_title": right[1],
                        "blocking_ids": sorted([left[0], right[0]]),
                        "overlap_minutes": overlap,
                        "overlap_start": tm.iso_text(max(left[2], right[2])),
                        "overlap_end": tm.iso_text(min(left[3], right[3])),
                        "message": f"固定事项「{left[1]}」与「{right[1]}」重叠 {overlap} 分钟。",
                    }
                )
    return conflicts


def _grid_cells(start: int, end: int, grid: int) -> set[int]:
    cells: set[int] = set()
    cursor = tm.floor_grid(start, grid)
    while cursor < end:
        if cursor + grid > start:
            cells.add(cursor)
        cursor += grid
    return cells


def _available_cells_for(
    normalized: NormalizedInput,
    task: dict[str, Any],
    stop: dict[str, Any] | None,
    *,
    honor_busy: bool,
) -> set[int]:
    grid = normalized.grid
    cells: set[int] = set()
    for window in normalized.available:
        cursor = tm.ceil_grid(window["start"], grid)
        while cursor + grid <= window["end"]:
            cells.add(cursor)
            cursor += grid
    lower = tm.ceil_grid(
        max(normalized.now, task["release_at"] or normalized.now), grid
    )
    upper = tm.floor_grid(task["effective_deadline"], grid)
    cells = {cell for cell in cells if lower <= cell and cell + grid <= upper}
    if stop:
        stop_cells = _grid_cells(stop["start"], stop["end"], grid)
        cells -= stop_cells
    if honor_busy:
        for busy in normalized.busy:
            busy_cells = _grid_cells(busy["start"], busy["end"], grid)
            cells -= busy_cells
    return cells


def _longest_run(cells: set[int], grid: int) -> int:
    longest = current = 0
    previous: int | None = None
    for cell in sorted(cells):
        if previous is not None and cell == previous + grid:
            current += 1
        else:
            current = 1
        longest = max(longest, current)
        previous = cell
    return longest


def _has_run(cells: set[int], count: int, grid: int) -> bool:
    if count <= 0:
        return True
    for cell in sorted(cells):
        if all(cell + i * grid in cells for i in range(count)):
            return True
    return False


class _DiagnosticRunner:
    def __init__(
        self,
        options: SolveOptions | None,
        total_time_s: float,
    ):
        self.options = options or DEFAULT_DIAGNOSTIC_OPTIONS
        self.deadline = _time.monotonic() + total_time_s
        self.truncated = False

    def solve(
        self,
        normalized: NormalizedInput,
        *,
        stop: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        remaining = self.deadline - _time.monotonic()
        if remaining <= 0:
            self.truncated = True
            return None
        options = SolveOptions(
            max_nodes=self.options.max_nodes,
            time_limit_s=min(self.options.time_limit_s, remaining),
        )
        result = solve(normalized, stop=stop, options=options)
        if result["proof"] == "timeout":
            self.truncated = True
        return result


def _with_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [dict(task) for task in tasks]


def build_conflicts(
    normalized: NormalizedInput,
    *,
    stop: dict[str, Any] | None = None,
    diagnostic_options: SolveOptions | None = None,
    total_time_s: float = 1.2,
) -> list[dict[str, Any]]:
    """Find a compact, data-derived explanation for infeasibility.

    A deletion-based minimal unsatisfiable core identifies which tasks are
    jointly responsible.  For each movable core member we then ask: keeping
    every other task, how many chunks of this task can still fit?  The unmet
    chunk, longest free contiguous run, and occupiers form the witness.
    """
    locked = _all_locked_conflicts(normalized)
    if locked:
        return locked
    if not normalized.tasks:
        return []

    runner = _DiagnosticRunner(diagnostic_options, total_time_s)
    grid = normalized.grid
    title_by_id = {task["id"]: task["title"] for task in normalized.tasks}
    title_by_id.update({item["id"]: item["title"] for item in normalized.busy})

    # First report any single task that already has no legal chunk by itself.
    # This is the clearest witness (for example: "stop at 19:00" leaves the
    # 15-minute form due tonight no eligible grid start at all).
    direct: list[dict[str, Any]] = []
    for target in normalized.tasks:
        required_cells = (target["chunk_minutes"] + grid - 1) // grid
        required_grid = required_cells * grid
        if target.get("fixed_start") is not None:
            start = target["fixed_start"]
            end = target["fixed_end"]
            blocked_by_stop = bool(
                stop
                and tm.overlaps(start, end, stop["start"], stop["end"])
            )
            blocked_by_busy = any(
                tm.overlaps(start, end, busy["start"], busy["end"])
                for busy in normalized.busy
            )
            impossible = (
                start < normalized.now
                or end > target["effective_deadline"]
                or blocked_by_stop
                or blocked_by_busy
            )
            if not impossible:
                continue
            blockers = sorted(
                busy["id"]
                for busy in normalized.busy
                if tm.overlaps(start, end, busy["start"], busy["end"])
            )
            blocker_titles = [
                f"「{title_by_id[blocker]}」" for blocker in blockers if blocker in title_by_id
            ]
            reason_label = "指定的收工时间" if blocked_by_stop else "不可移动的限制"
            message = (
                f"「{target['title']}」保留的个人计划需要连续 {required_grid} 分钟，不能移动，"
                f"但被{reason_label}挡住。"
            )
            if blocker_titles:
                message += "相关占用：" + "、".join(blocker_titles) + "。"
            direct.append(
                {
                    "kind": "fixed_work_block",
                    "task_id": target["id"],
                    "title": target["title"],
                    "required": required_grid,
                    "required_grid_minutes": required_grid,
                    "actual_minutes": target["chunk_minutes"],
                    "best_free": 0,
                    "best_free_minutes": 0,
                    "blocking_task_ids": blockers,
                    "blocking_titles": blocker_titles,
                    "unplaced_chunks": 1,
                    "unplaced_work_minutes": target["chunk_minutes"],
                    "max_placeable_chunks": 0,
                    "requested_chunks": 1,
                    "message": message,
                }
            )
            continue
        with_busy = _available_cells_for(normalized, target, stop, honor_busy=True)
        if _has_run(with_busy, required_cells, grid):
            continue
        without_busy = _available_cells_for(normalized, target, stop, honor_busy=False)
        blockers: set[str] = set()
        for cell in sorted(without_busy):
            window_cells = [cell + i * grid for i in range(required_cells)]
            if any(item not in without_busy for item in window_cells):
                continue
            for busy in normalized.busy:
                if any(
                    tm.overlaps(item, item + grid, busy["start"], busy["end"])
                    for item in window_cells
                ):
                    blockers.add(busy["id"])
        blocker_titles = [
            f"「{title_by_id[blocker]}」" for blocker in sorted(blockers) if blocker in title_by_id
        ]
        best_free = _longest_run(with_busy, grid) * grid
        message = (
            f"「{target['title']}」的一段需要连续 {required_grid} 分钟，"
            f"按当前限制最长只余 {best_free} 分钟空档。"
        )
        if blocker_titles:
            message += "相关占用：" + "、".join(blocker_titles) + "。"
        direct.append(
            {
                "kind": "contiguous_window",
                "task_id": target["id"],
                "title": target["title"],
                "required": required_grid,
                "required_grid_minutes": required_grid,
                "actual_minutes": target["chunk_minutes"],
                "best_free": best_free,
                "best_free_minutes": best_free,
                "blocking_task_ids": sorted(blockers),
                "blocking_titles": blocker_titles,
                "unplaced_chunks": target["chunk_count"],
                "unplaced_work_minutes": target["chunk_count"] * target["chunk_minutes"],
                "max_placeable_chunks": 0,
                "requested_chunks": target["chunk_count"],
                "message": message,
            }
        )
    if direct:
        direct.sort(
            key=lambda item: (
                -int(item.get("unplaced_work_minutes", 0)),
                -int(item.get("required_grid_minutes", 0)),
                str(item.get("task_id", "")),
            )
        )
        return direct[:2]

    # Deletion-based minimal unsatisfiable core.
    core = [dict(task) for task in normalized.tasks]
    for task in list(normalized.tasks):
        if len(core) <= 1:
            break
        trial_tasks = [item for item in core if item["id"] != task["id"]]
        trial = replace(normalized, tasks=_with_tasks(trial_tasks))
        result = runner.solve(trial, stop=stop)
        if result is None:
            break
        if result["status"] == "infeasible":
            core = trial_tasks
        elif result["status"] == "unknown":
            break

    movable_core = [task for task in core if task.get("fixed_start") is None and not task.get("pinned_window")]
    targets = movable_core or [task for task in core if task.get("fixed_start") is None]
    conflicts: list[dict[str, Any]] = []

    for target in targets:
        task_id = target["id"]
        chunk_count = target["chunk_count"]
        max_placeable: int | None = None
        partial: dict[str, Any] | None = None
        for kept in range(chunk_count - 1, -1, -1):
            if kept == 0:
                trial_tasks = [t for t in core if t["id"] != task_id]
            else:
                trial_tasks = []
                for t in core:
                    item = dict(t)
                    if item["id"] == task_id:
                        item["chunk_count"] = kept
                    trial_tasks.append(item)
            trial = replace(normalized, tasks=_with_tasks(trial_tasks))
            result = runner.solve(trial, stop=stop)
            if result is None:
                break
            if result["status"] == "feasible":
                max_placeable = kept
                partial = result
                break
            # Infeasible: try a smaller kept count.  Unknown: stop this probe.
            if result["status"] == "unknown":
                break
        if max_placeable is None or partial is None:
            continue
        if max_placeable >= chunk_count:
            continue

        required_cells = (target["chunk_minutes"] + grid - 1) // grid
        base_allowed = _available_cells_for(normalized, target, stop, honor_busy=True)
        partial_work_cells: set[int] = set()
        placed_target_cells: set[int] = set()
        other_work_cells: dict[int, set[str]] = {}
        for block in partial.get("blocks", []):
            cells = _grid_cells(block["start_minute"], block["end_minute"], grid)
            partial_work_cells |= cells
            if block["task_id"] == task_id:
                placed_target_cells |= cells
            else:
                for cell in cells:
                    other_work_cells.setdefault(cell, set()).add(block["task_id"])
        free_cells = base_allowed - partial_work_cells
        best_free_cells = _longest_run(free_cells, grid)

        raw_allowed = _available_cells_for(normalized, target, stop, honor_busy=False)
        blockers: set[str] = set()
        for cell in sorted(raw_allowed):
            if cell + required_cells * grid > target["effective_deadline"] + grid:
                continue
            window_cells = [cell + i * grid for i in range(required_cells)]
            if any(item not in raw_allowed for item in window_cells):
                continue
            window_set = set(window_cells)
            if window_set <= placed_target_cells:
                continue
            for item in window_cells:
                blockers.update(other_work_cells.get(item, set()))
            for busy in normalized.busy:
                if any(
                    tm.overlaps(item, item + grid, busy["start"], busy["end"])
                    for item in window_cells
                ):
                    blockers.add(busy["id"])
        blocker_titles: list[str] = []
        for blocker in sorted(blockers):
            if blocker not in title_by_id:
                continue
            if blocker == task_id:
                continue
            blocker_titles.append(f"「{title_by_id[blocker]}」")
        required_grid = required_cells * grid
        best_free = best_free_cells * grid
        unplaced_chunks = chunk_count - max_placeable
        message = (
            f"「{target['title']}」的一段需要连续 {required_grid} 分钟，"
            f"按当前限制最长只余 {best_free} 分钟空档。"
        )
        if blocker_titles:
            message += "相关占用：" + "、".join(blocker_titles) + "。"
        conflicts.append(
            {
                "kind": "contiguous_window",
                "task_id": task_id,
                "title": target["title"],
                "required": required_grid,
                "required_grid_minutes": required_grid,
                "actual_minutes": target["chunk_minutes"],
                "best_free": best_free,
                "best_free_minutes": best_free,
                "blocking_task_ids": sorted(b for b in blockers if b != task_id),
                "blocking_titles": blocker_titles,
                "unplaced_chunks": unplaced_chunks,
                "unplaced_work_minutes": unplaced_chunks * target["chunk_minutes"],
                "max_placeable_chunks": max_placeable,
                "requested_chunks": chunk_count,
                "message": message,
            }
        )

    conflicts.sort(
        key=lambda item: (
            -int(item.get("unplaced_work_minutes", 0)),
            -int(item.get("required_grid_minutes", 0)),
            str(item.get("task_id", "")),
        )
    )
    if runner.truncated and conflicts:
        conflicts[0]["diagnostic_partial"] = True
    if not conflicts:
        fallback = {
            "kind": "diagnostic_incomplete" if runner.truncated else "capacity",
            "message": "无法在诊断预算内定位单一工作段；请查看完整的最早方案与各任务可用时间。",
            "diagnostic_partial": runner.truncated,
        }
        return [fallback]
    return conflicts[:2]


def tight_items(
    normalized: NormalizedInput, result: dict[str, Any]
) -> list[dict[str, Any]]:
    """Tasks whose last work ends exactly at the effective deadline."""
    if result.get("status") != "feasible":
        return []
    tasks = {task["id"]: task for task in normalized.tasks}
    last_end: dict[str, int] = {}
    for block in result.get("blocks", []):
        end = int(block["end_minute"])
        last_end[block["task_id"]] = max(last_end.get(block["task_id"], end), end)
    items: list[dict[str, Any]] = []
    for task_id, end in sorted(last_end.items()):
        task = tasks.get(task_id)
        if task is None or task.get("pinned_window"):
            continue
        margin = task["effective_deadline"] - end
        if margin == 0:
            items.append(
                {
                    "task_id": task_id,
                    "title": task["title"],
                    "finish": tm.iso_text(end),
                    "finish_local": tm.local_clock_text(end),
                    "deadline": tm.iso_text(task["deadline"]),
                    "effective_deadline": tm.iso_text(task["effective_deadline"]),
                    "margin_minutes": margin,
                    "buffer_minutes": normalized.buffer_minutes,
                    "buffer_applied": task.get("buffer_applied", 0),
                }
            )
    return items


def build_repairs(
    normalized: NormalizedInput,
    *,
    baseline: dict[str, Any],
    proposal: dict[str, Any],
    stop: dict[str, Any] | None,
    options: SolveOptions | None = None,
) -> list[dict[str, Any]]:
    """Only propose an extension that has been re-solved on this input."""
    repairs: list[dict[str, Any]] = []
    if stop is None or proposal["status"] != "infeasible":
        return repairs
    if baseline["status"] != "feasible" or not baseline.get("optimal"):
        return repairs
    finish = baseline["finish_minutes"]
    stop_day = tm.local_date(stop["start"])
    if tm.local_date(finish) != stop_day:
        return repairs
    if finish <= stop["start"]:
        return repairs
    at = tm.local_clock_text(finish)
    extended_stop = make_stop_constraint(stop_day, at)
    verification = solve(
        normalized, stop=extended_stop, options=options or SolveOptions()
    )
    if verification["status"] != "feasible":
        return repairs
    repairs.append(
        {
            "op": "stop_work",
            "date": stop_day.isoformat(),
            "at": at,
            "extra_minutes": int(finish - stop["start"]),
            "verified": True,
            "earliest_proved": bool(
                verification.get("optimal") and baseline.get("optimal")
            ),
            "report_buffer_minutes": normalized.buffer_minutes,
            "finish": tm.iso_text(verification["finish_minutes"]),
            "label": f"改成 {at} 收工",
            "summary": f"多留 {int(finish - stop['start'])} 分钟即可排下",
            "kind": "extend_tonight",
        }
    )
    return repairs


def evaluate_stop(
    normalized: NormalizedInput,
    *,
    stop_day: date | str,
    at: str,
    baseline: dict[str, Any] | None = None,
    options: SolveOptions | None = None,
    diagnostic_options: SolveOptions | None = None,
    total_diagnostic_time_s: float = 1.2,
) -> dict[str, Any]:
    """Solve the unrestricted baseline and a requested stop-work point."""
    stop = make_stop_constraint(stop_day, at)
    baseline = baseline or solve(normalized, options=options)
    proposal = solve(normalized, stop=stop, options=options)
    if proposal["status"] == "feasible":
        feasible: bool | None = True
        extend: int | None = 0
    elif proposal["status"] == "infeasible":
        feasible = False
        extend = None
        if baseline["status"] == "feasible" and baseline.get("optimal"):
            extend = max(0, int(baseline["finish_minutes"] - stop["start"]))
    else:
        feasible = None
        extend = None
    conflicts: list[dict[str, Any]] = []
    if proposal["status"] == "infeasible":
        conflicts = build_conflicts(
            normalized,
            stop=stop,
            diagnostic_options=diagnostic_options,
            total_time_s=total_diagnostic_time_s,
        )
    repairs = build_repairs(
        normalized,
        baseline=baseline,
        proposal=proposal,
        stop=stop,
        options=options,
    )
    requested = {
        "date": stop["date"],
        "at": stop["at"],
        "stop_at": stop["stop_at"],
        "stop_minute": stop["start"],
        "feasible": feasible,
        "status": proposal["status"],
        "proof": proposal["proof"],
        "optimal": bool(proposal.get("optimal")),
        "finish": proposal.get("finish"),
        "finish_local": proposal.get("finish_local"),
        "extend_minutes": extend,
        "allowed_to_relax_stop": stop["end"],
    }
    fixed_after = [
        {
            "id": busy["id"],
            "title": busy["title"],
            "start": tm.iso_text(busy["start"]),
            "end": tm.iso_text(busy["end"]),
            "kind": busy.get("kind", "fixed"),
        }
        for busy in normalized.busy
        if tm.overlaps(busy["start"], busy["end"], stop["start"], stop["end"])
    ]
    requested["fully_free"] = not fixed_after
    requested["fixed_after_stop"] = fixed_after
    return {
        "stop": stop,
        "baseline": baseline,
        "proposal": proposal,
        "requested": requested,
        "conflicts": conflicts,
        "repairs": repairs,
    }


def _tonight_minutes(normalized: NormalizedInput, result: dict[str, Any]) -> int:
    target_day = tm.local_date(normalized.now)
    return sum(
        int(block["real_minutes"])
        for block in result.get("blocks", [])
        if tm.local_date(int(block["start_minute"])) == target_day
    )


def _short_item(item: dict[str, Any]) -> str:
    if item.get("field") == "deadline":
        return f"「{item.get('title', item.get('task_id'))}」缺明确截止时间"
    return f"「{item.get('title', item.get('task_id'))}」估时未填或为 0"


def build_explanation(
    normalized: NormalizedInput,
    evaluation: dict[str, Any],
    *,
    extra_repairs: list[dict[str, Any]] | None = None,
    context_warnings: list[str] | None = None,
    coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    baseline = evaluation["baseline"]
    proposal = evaluation["proposal"]
    requested = evaluation["requested"]
    conflicts = evaluation.get("conflicts") or []
    base_coverage = normalized.coverage()
    coverage = coverage if coverage is not None else base_coverage
    missing = coverage.get("missing", base_coverage["missing"])
    overdue = coverage.get("overdue_items", base_coverage["overdue_items"])
    included = int(coverage.get("included", base_coverage["included"]))
    unknown_count = int(coverage.get("unknown", base_coverage["unknown"]))
    overdue_count = int(coverage.get("overdue", base_coverage["overdue"]))
    has_stop = requested.get("stop_at") is not None
    stop_clock = requested.get("at")
    all_repairs = list(evaluation.get("repairs") or []) + list(extra_repairs or [])
    primary = conflicts[0] if conflicts else None
    locked_mode = bool(primary and primary.get("kind") == "locked_overlap")

    notes: list[str] = []
    coverage_note = ""
    if missing:
        titles = "、".join(_short_item(item) for item in missing[:4])
        more = f" 等 {len(missing)} 项" if len(missing) > 4 else ""
        coverage_note = f"另有 {unknown_count} 项资料不足未纳入：{titles}{more}。"
    overdue_note = ""
    if overdue:
        names = "、".join(f"「{item['title']}」" for item in overdue[:4])
        overdue_note = f"另有 {overdue_count} 项已超过原截止时间（{names}），需要另填个人目标，不能按原时限排入。"
    data_warnings = [note for note in (coverage_note, overdue_note) if note]
    data_warnings.extend(context_warnings or [])

    result_for_tight = proposal if proposal.get("status") == "feasible" else baseline
    tight = tight_items(normalized, result_for_tight)
    tight_note = ""
    if tight:
        names = "、".join(f"「{item['title']}」" for item in tight)
        tight_note = f"{names}刚好在生效截止点完成，没有提交余量（提交缓冲 {normalized.buffer_minutes} 分钟）。"
    fixed_note = ""
    if requested.get("fixed_after_stop"):
        parts = "、".join(
            f"「{item['title']}」{item['start'][11:16]}–{item['end'][11:16]}"
            for item in requested["fixed_after_stop"][:3]
        )
        fixed_note = f"学习任务可以停下，但仍有固定安排：{parts}，不能完全自由。"

    tone = "ok"
    repair_note = ""
    why: list[str] = []
    headline: str
    reason: str
    status = proposal["status"]

    if locked_mode:
        headline = "固定安排相撞，先核对两方"
        tone = "danger"
        reason = "；".join(str(item.get("message", "")) for item in conflicts)
        why.extend(str(item.get("message", "")) for item in conflicts)
    elif included == 0:
        if missing and not overdue:
            headline = "资料不足，暂不能判断今晚能否收工"
            tone = "muted"
            reason = "没有已建模的可排事项。" + coverage_note
        elif overdue:
            headline = "原截止时间已过，需要重设个人目标"
            tone = "danger"
            reason = overdue_note + (" " + coverage_note if coverage_note else "")
        elif status == "infeasible":
            headline = "当前没有可排入的事项，且存在固定冲突"
            tone = "danger"
            reason = "请先检查固定占用。"
        else:
            headline = "暂没有需要排程的已确认事项"
            tone = "muted"
            reason = "输入里没有已确认、资料齐全的必做事项；这不等于今晚绝对没有别的通知。"
    elif status == "feasible":
        finish_local = (proposal.get("finish_local") or baseline.get("finish_local") or "--:--")
        if proposal.get("proof") in {"timeout", "model_truncated"}:
            headline = "已找到可行安排，可能还能更早"
            tone = "warn"
            if proposal.get("proof") == "model_truncated":
                reason = f"已找到一版可行安排（当前方案 {finish_local} 收工），但可拆段组合没有枚举完（已截断），尚未证明最早。"
            else:
                reason = f"已找到一版可行安排（当前方案 {finish_local} 收工），但搜索预算已用完，尚未证明最早。"
        elif has_stop and baseline.get("status") == "feasible" and baseline.get("optimal"):
            tone = "ok"
            headline = f"排得下，最早 {finish_local} 可以收工"
            if proposal.get("finish_minutes", 0) < requested.get("stop_minute", 0):
                headline = f"排得下，最早 {finish_local} 就能收工"
            minutes_tonight = _tonight_minutes(normalized, proposal)
            reason = f"按试排方案，最早 {finish_local} 就能收工。今晚共安排 {minutes_tonight} 分钟。"
        else:
            headline = f"最早 {finish_local} 可以收工"
            minutes_tonight = _tonight_minutes(normalized, proposal)
            reason = f"按试排方案，最早 {finish_local} 就能收工。今晚共安排 {minutes_tonight} 分钟。"
        if tight_note:
            reason += tight_note
            tone = "warn" if tone == "ok" else tone
        if fixed_note:
            reason += fixed_note
            tone = "warn" if tone in {"ok", "muted"} else tone
            why.append(fixed_note)
        why.append(f"今晚上限内共安排 {_tonight_minutes(normalized, proposal)} 分钟。")
        if tight_note:
            why.append(tight_note)
        repair_note = ""
    elif status == "infeasible":
        tone = "danger"
        primary_message = str(primary.get("message", "")) if primary else ""
        if baseline.get("status") == "feasible" and baseline.get("optimal") and has_stop:
            ext = requested.get("extend_minutes")
            headline = f"至少还差 {ext} 分钟" if ext is not None else "按这个收工点排不下"
            tonight_minutes = _tonight_minutes(normalized, baseline)
            finish_local = baseline.get("finish_local") or "--:--"
            reason = f"今晚最早方案需要 {tonight_minutes} 分钟；如果坚持 {stop_clock} 收工，"
            if primary_message:
                reason += primary_message
            reason += f"最早可收工 {finish_local}"
            if ext is not None:
                reason += f"，至少还差 {ext} 分钟。"
            else:
                reason += "。"
            why.append(f"最少需要把今晚工作延长 {ext} 分钟（最早方案 {finish_local}）。" if ext is not None else f"最早方案为 {finish_local}。")
        elif baseline.get("status") == "feasible" and has_stop:
            headline = "按这个收工点排不下"
            reason = "当前收工限制下无法把所有必做工作排完；已有方案尚未证明最早，不能给出确定的还差分钟数。"
            if primary_message:
                reason += primary_message
        else:
            headline = "原时限内排不下"
            reason = "当前约束下无法把所有必做工作段排完。"
            if primary_message:
                reason += primary_message
            else:
                reason += "完整工作段放不进零散空档，或截止前容量不足。"
        if primary:
            why.append(primary_message)
        if all_repairs:
            steps: list[str] = []
            for repair in all_repairs:
                if repair.get("op") == "stop_work":
                    steps.append(
                        f"把收工延后到 {repair.get('at')}（多留 {repair.get('extra_minutes')} 分钟），已重新求解验证"
                    )
                else:
                    steps.append(str(repair.get("summary") or repair.get("label") or "换一个方案"))
            repair_note = "可以补救：" + "；".join(steps) + "。"
        elif baseline.get("status") == "infeasible":
            repair_note = "仅延后今晚收工不能解除结构性冲突；可调整临时可用时段、核实截止或补齐估时后重算。"
    else:  # unknown / timeout with no feasible best
        headline = "计算未完成，不能判断排不排得下"
        tone = "muted"
        reason = "搜索预算已用完且尚未找到可行解。这不是无解，也不是资料不足；可缩短范围或稍后重试。"
        why.append(reason)

    if coverage_note and included > 0:
        reason += coverage_note
        why.append(coverage_note)
    if overdue_note and included > 0:
        reason += overdue_note
        why.append(overdue_note)
    for warning in context_warnings or []:
        if warning not in why:
            why.append(warning)

    return {
        "headline": headline,
        "reason": reason,
        "tone": tone,
        "coverage_note": coverage_note,
        "overdue_note": overdue_note,
        "tight_note": tight_note,
        "fixed_note": fixed_note,
        "repair_note": repair_note,
        "why": why,
        "tight_items": tight,
        "data_warnings": data_warnings,
    }
