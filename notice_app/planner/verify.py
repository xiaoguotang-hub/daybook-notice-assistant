"""Independent verifier for planner schedules.

This module deliberately does not import the solver or its candidate builder.
It starts again from the normalized input and the returned blocks, recomputes
every interval, grid reservation, availability/dependency/deadline constraint,
fixed collision, duplicate segment and finish time.  A feasible result that
fails verification must never be shown as a plan.
"""
from __future__ import annotations

from typing import Any

from .input import NormalizedInput
from . import timeutil as tm


class VerificationError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("；".join(errors[:5]))


def _cells_for(start: int, end: int, grid: int) -> list[int]:
    """Grid cells (by aligned start minute) intersecting a real interval."""
    cells: list[int] = []
    cursor = tm.floor_grid(start, grid)
    while cursor < end:
        if cursor + grid > start:
            cells.append(cursor)
        cursor += grid
    return cells


def verify_schedule(
    normalized: NormalizedInput,
    blocks: list[dict[str, Any]],
    *,
    stop: dict[str, Any] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    grid = normalized.grid
    tasks = {task["id"]: task for task in normalized.tasks}
    seen_ids: set[str] = set()
    seen_slots: set[tuple[str, int]] = set()
    occupied_cells: dict[int, str] = {}
    tonight_ends: list[int] = []
    target_day = tm.local_date(normalized.now)
    blocks_by_task: dict[str, list[dict[str, Any]]] = {task_id: [] for task_id in tasks}

    if not isinstance(blocks, list):
        return {"ok": False, "errors": ["blocks 必须是数组"], "computed_finish_minutes": None}
    for position, block in enumerate(blocks):
        prefix = f"blocks[{position}]"
        if not isinstance(block, dict):
            errors.append(f"{prefix} 不是对象")
            continue
        block_id = str(block.get("block_id") or "")
        if block_id in seen_ids:
            errors.append(f"block_id 重复：{block_id}")
        seen_ids.add(block_id)
        task_id = block.get("task_id")
        task = tasks.get(task_id)
        if task is None:
            errors.append(f"{prefix} 引用了未纳入任务：{task_id}")
            continue
        segment = block.get("segment")
        if isinstance(segment, bool) or not isinstance(segment, int) or not (1 <= segment <= task["chunk_count"]):
            errors.append(f"{prefix} 的 segment 超出 task.chunk_count：{segment}")
            continue
        slot = (task_id, segment)
        if slot in seen_slots:
            errors.append(f"同一任务段被重复安排：{task_id}#{segment}")
            continue
        seen_slots.add(slot)
        blocks_by_task[task_id].append(block)
        try:
            start = tm.parse_aware_iso(block.get("start"), field=f"{prefix}.start")
            end = tm.parse_aware_iso(block.get("end"), field=f"{prefix}.end")
            grid_start = tm.parse_aware_iso(block.get("grid_start"), field=f"{prefix}.grid_start")
            grid_end = tm.parse_aware_iso(block.get("grid_end"), field=f"{prefix}.grid_end")
        except ValueError as exc:
            errors.append(f"{prefix}: {exc}")
            continue
        if end - start != task["chunk_minutes"]:
            errors.append(
                f"{prefix} 时长 {end - start} 与估时 {task['chunk_minutes']} 不一致"
            )
        if start >= end:
            errors.append(f"{prefix} 的开始时间不早于结束时间")
        if "real_minutes" in block and block.get("real_minutes") != task["chunk_minutes"]:
            errors.append(f"{prefix} real_minutes 与输入不一致")
        if block.get("kind") != "work":
            errors.append(f"{prefix} kind 必须为 work")
        if bool(block.get("locked")) != bool(task.get("fixed_start") is not None):
            errors.append(f"{prefix} locked 标记与输入不符")
        if block.get("title") != task["title"]:
            errors.append(f"{prefix} 标题与输入不一致")
        if task.get("fixed_start") is not None:
            if start != task["fixed_start"] or end != task["fixed_end"]:
                errors.append(f"{prefix} 固定工作块被移动")
        else:
            required_cells = (task["chunk_minutes"] + grid - 1) // grid
            expected_grid_end = start + required_cells * grid
            if start % grid != 0:
                errors.append(f"{prefix} 起点不在 {grid} 分钟网格上：{tm.iso_text(start)}")
            if grid_start != start or grid_end != expected_grid_end:
                errors.append(f"{prefix} 的网格占位与真实时长不一致")
            if start < tm.ceil_grid(normalized.now, grid):
                errors.append(f"{prefix} 早于当前时间网格起点")
            if task.get("release_at") is not None and start < tm.ceil_grid(task["release_at"], grid):
                errors.append(f"{prefix} 早于最早开工时间")
            if grid_end > tm.floor_grid(task["effective_deadline"], grid):
                errors.append(f"{prefix} 的网格结束时间超过生效截止上限")
        if end > task["effective_deadline"]:
            errors.append(f"{prefix} 实际结束时间超过生效截止上限")
        if task.get("pinned") and task.get("fixed_start") is None:
            # A pinned single-window task still has to be at its only feasible
            # start.  The generic checks already cover that via release/end.
            pass
        if start < normalized.now:
            errors.append(f"{prefix} 早于计算时点")

        cells = _cells_for(start, end, grid)
        expected_reserved = len(cells) * grid
        if block.get("reserved_minutes") not in (None, expected_reserved):
            errors.append(f"{prefix} reserved_minutes 与实际占格不一致")
        if "grid_slack_minutes" in block and block.get("grid_slack_minutes") != expected_reserved - (end - start):
            errors.append(f"{prefix} grid_slack_minutes 与实际占格不一致")

        for cell in cells:
            if cell in occupied_cells:
                errors.append(
                    f"{prefix} 与 {occupied_cells[cell]} 占用同一格 {tm.iso_text(cell)}"
                )
            else:
                occupied_cells[cell] = f"{block_id or task_id}#{segment}"
            # Available windows are merged; require the whole cell to be open.
            if task.get("fixed_start") is None and not any(
                window["start"] <= cell and cell + grid <= window["end"]
                for window in normalized.available
            ):
                errors.append(f"{prefix} 使用了未开放的格 {tm.iso_text(cell)}")
            for busy in normalized.busy:
                if cell < busy["end"] and busy["start"] < cell + grid:
                    errors.append(
                        f"{prefix} 与固定占用「{busy['title']}」相交格 {tm.iso_text(cell)}"
                    )
            if stop is not None and cell < stop["end"] and stop["start"] < cell + grid:
                errors.append(f"{prefix} 违反收工限制，占用 {tm.iso_text(cell)}")
        if tm.local_date(start) == target_day:
            tonight_ends.append(end)

    for task_id, task in tasks.items():
        placed_segments = sorted(
            block.get("segment") for block in blocks_by_task.get(task_id, [])
            if isinstance(block.get("segment"), int)
        )
        expected = list(range(1, task["chunk_count"] + 1))
        if placed_segments != expected:
            errors.append(
                f"任务 {task_id} 需要段 {expected}，实际为 {placed_segments}"
            )

    finish_minutes = max([tm.ceil_grid(normalized.now, grid), *tonight_ends])
    return {
        "ok": not errors,
        "errors": errors,
        "computed_finish_minutes": finish_minutes,
        "computed_finish": tm.iso_text(finish_minutes),
        "planned_tasks": len(tasks),
        "planned_blocks": len(seen_slots),
    }


def verify_result(
    normalized: NormalizedInput,
    result: dict[str, Any],
    *,
    stop: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify a solver result, including metadata consistency."""
    errors: list[str] = []
    status = result.get("status")
    proof = result.get("proof")
    blocks = result.get("blocks") or []
    if status not in {"feasible", "infeasible", "unknown"}:
        errors.append(f"未知求解状态：{status}")
    if status == "feasible":
        detail = verify_schedule(normalized, blocks, stop=stop)
        errors.extend(detail["errors"])
        computed = detail["computed_finish_minutes"]
        if computed is not None and result.get("finish_minutes") != computed:
            errors.append(
                f"返回最早收工 {result.get('finish_minutes')} 与重算 {computed} 不一致"
            )
        if computed is not None and result.get("finish") != tm.iso_text(computed):
            errors.append("返回 finish ISO 与重算不一致")
        if proof == "exhaustive_grid" and result.get("optimal") is not True:
            errors.append("穷举完成的可行解应标记 optimal=true")
        if proof == "lower_bound" and result.get("optimal") is not True:
            errors.append("达到下界的可行解应标记 optimal=true")
        if proof == "timeout" and result.get("optimal") is not False:
            errors.append("超时得到的可行解只能标记 optimal=false")
    else:
        if blocks:
            errors.append(f"{status} 结果不应带 blocks")
        if proof == "timeout" and status != "unknown":
            errors.append("未找到可行解且超时必须返回 unknown")
        if status == "infeasible" and proof not in {"exhaustive_grid", "fixed_conflict"}:
            errors.append("无解必须带 exhaustive_grid 或 fixed_conflict 证明")
        if status == "unknown" and proof != "timeout":
            errors.append("unknown 目前只对应 timeout")
    return {
        "ok": not errors,
        "errors": errors,
        "checked_status": status,
        "checked_blocks": len(blocks),
    }


def assert_valid_schedule(
    normalized: NormalizedInput,
    result: dict[str, Any],
    *,
    stop: dict[str, Any] | None = None,
) -> dict[str, Any]:
    verdict = verify_result(normalized, result, stop=stop)
    if not verdict["ok"]:
        raise VerificationError(verdict["errors"])
    return verdict
