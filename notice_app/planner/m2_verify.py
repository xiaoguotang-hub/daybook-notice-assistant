"""Independent verifier for M2 schedules (does not use m2_solver)."""
from __future__ import annotations

from typing import Any

from .m2_model import M2Model, _travel_required
from . import timeutil as tm


class M2VerificationError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("；".join(errors[:5]))


def _cells_for(start: int, end: int, grid: int) -> list[int]:
    cells: list[int] = []
    cursor = tm.floor_grid(start, grid)
    while cursor < end:
        if cursor + grid > start:
            cells.append(cursor)
        cursor += grid
    return cells


def _intervals_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def verify_m2_schedule(
    model: M2Model,
    blocks: list[dict[str, Any]],
    *,
    stop: dict[str, Any] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    grid = model.grid
    tasks = {task["id"]: task for task in model.tasks}
    if not isinstance(blocks, list):
        return {"ok": False, "errors": ["blocks 必须是数组"], "computed_finish_minutes": None}
    seen_ids: set[str] = set()
    occupied: dict[int, str] = {}
    resource_cells: dict[str, dict[int, str]] = {rid: {} for rid in model.resources}
    by_task: dict[str, list[dict[str, Any]]] = {task_id: [] for task_id in tasks}
    scheduled: list[dict[str, Any]] = []
    target_day = tm.local_date(model.now)
    tonight_ends: list[int] = []

    for position, block in enumerate(blocks):
        prefix = f"blocks[{position}]"
        if not isinstance(block, dict):
            errors.append(f"{prefix} 不是对象")
            continue
        block_id = str(block.get("block_id") or "")
        if not block_id or block_id in seen_ids:
            errors.append(f"{prefix} block_id 缺失或重复：{block_id}")
        seen_ids.add(block_id)
        task_id = block.get("task_id")
        task = tasks.get(task_id)
        if task is None:
            errors.append(f"{prefix} 引用了未纳入任务：{task_id}")
            continue
        by_task[task_id].append(block)
        try:
            start = tm.parse_aware_iso(block.get("start"), field=f"{prefix}.start")
            end = tm.parse_aware_iso(block.get("end"), field=f"{prefix}.end")
            grid_start = tm.parse_aware_iso(block.get("grid_start"), field=f"{prefix}.grid_start")
            grid_end = tm.parse_aware_iso(block.get("grid_end"), field=f"{prefix}.grid_end")
        except ValueError as exc:
            errors.append(f"{prefix}: {exc}")
            continue
        if end <= start:
            errors.append(f"{prefix} 开始不早于结束")
        if block.get("kind") != "work":
            errors.append(f"{prefix} kind 必须为 work")
        if block.get("title") != task["title"]:
            errors.append(f"{prefix} 标题与任务不一致")
        duration = end - start
        if block.get("real_minutes") != duration:
            errors.append(f"{prefix} real_minutes 与实际时长不一致")
        if block.get("location") != task.get("location"):
            errors.append(f"{prefix} location 与任务不一致")
        block_resources = list(block.get("resources") or [])
        if sorted(block_resources) != sorted(task.get("resources") or []):
            errors.append(f"{prefix} resources 与任务不一致")
        for rid in block_resources:
            if rid not in model.resources:
                errors.append(f"{prefix} 引用未声明资源 {rid}")
        try:
            expected_start_cell = tm.floor_grid(start, grid)
            expected_end_cell = tm.floor_grid(end - 1, grid) + grid
        except Exception:
            continue
        cells = _cells_for(start, end, grid)
        if not cells:
            errors.append(f"{prefix} 的有效时段为空，无法核对占格/资源")
            continue
        if grid_start != cells[0] or grid_end != cells[-1] + grid:
            errors.append(f"{prefix} grid_start/grid_end 与真实时段不一致")
        if block.get("reserved_minutes") != len(cells) * grid:
            errors.append(f"{prefix} reserved_minutes 与相交格不一致")
        if block.get("grid_slack_minutes") != len(cells) * grid - duration:
            errors.append(f"{prefix} grid_slack_minutes 不一致")
        if bool(block.get("locked")) != bool(
            any(
                locked["start"] == start and locked["end"] == end
                for locked in task.get("locked_jobs") or []
            )
        ):
            errors.append(f"{prefix} locked 标记与锁定块不符")
        if block.get("locked"):
            if not any(
                locked["start"] == start and locked["end"] == end
                for locked in task.get("locked_jobs") or []
            ):
                errors.append(f"{prefix} 不是任务声明的锁定块却标注 locked")
        else:
            if start % grid != 0:
                errors.append(f"{prefix} 可变起点不在网格上")
            if start < tm.ceil_grid(model.now, grid):
                errors.append(f"{prefix} 早于当前时间")
            if task.get("release_at") is not None and start < tm.ceil_grid(task["release_at"], grid):
                errors.append(f"{prefix} 早于 release_at")
            if grid_end > tm.floor_grid(task["effective_deadline"], grid):
                errors.append(f"{prefix} 占格超过生效截止上限")
            # Every reserved cell individually must be fully inside one
            # opened availability window.
            for cell in cells:
                if not any(
                    window["start"] <= cell and cell + grid <= window["end"]
                    for window in model.available
                ):
                    errors.append(f"{prefix} 使用了未开放的格 {tm.iso_text(cell)}")
                    break
        if end > task["effective_deadline"]:
            errors.append(f"{prefix} 超过生效截止上限")
        if start < model.now:
            errors.append(f"{prefix} 早于计算时点")
        if block.get("virtual") != bool(task.get("virtual")):
            errors.append(f"{prefix} virtual 标记与任务不一致")

        for cell in cells:
            if cell in occupied:
                errors.append(f"{prefix} 与 {occupied[cell]} 占用同一格 {tm.iso_text(cell)}")
            else:
                occupied[cell] = block_id or task_id
            for busy in model.busy:
                if cell < busy["end"] and busy["start"] < cell + grid:
                    errors.append(f"{prefix} 与固定安排「{busy['title']}」相交格 {tm.iso_text(cell)}")
            if stop is not None and cell < stop["end"] and stop["start"] < cell + grid:
                errors.append(f"{prefix} 违反收工限制，占用 {tm.iso_text(cell)}")
        for rid in block_resources:
            allowed = model.resource_allowed.get(rid)
            if allowed is not None and any(cell not in allowed for cell in cells):
                errors.append(f"{prefix} 使用了资源 {rid} 未开放的时段")
            for cell in cells:
                if cell in resource_cells[rid]:
                    errors.append(
                        f"{prefix} 与 {resource_cells[rid][cell]} 在同一格争用独占资源 {rid}"
                    )
                else:
                    resource_cells[rid][cell] = block_id or task_id
        if tm.local_date(start) == target_day:
            tonight_ends.append(end)
        scheduled.append(
            {
                "id": block_id or task_id,
                "title": task["title"],
                "start": start,
                "end": end,
                "location": block.get("location"),
                "kind": "work",
            }
        )

    # Fixed busy items also join the travel/fixed-collision graph.
    for busy in model.busy:
        scheduled.append(
            {
                "id": busy["id"],
                "title": busy["title"],
                "start": busy["start"],
                "end": busy["end"],
                "location": busy.get("location"),
                "kind": "busy",
            }
        )
    if model.fixed_conflicts:
        errors.append("模型存在固定冲突，不应返回可行计划")
    for index, left in enumerate(scheduled):
        for right in scheduled[index + 1 :]:
            if left["kind"] == "busy" and right["kind"] == "busy":
                # Busy-busy overlap is a fixed conflict; the solver must not
                # return feasible when one exists.
                if _intervals_overlap(left["start"], left["end"], right["start"], right["end"]):
                    errors.append(f"固定安排「{left['title']}」与「{right['title']}」重叠")
                # Resource conflicts among busy were checked in model, but
                # direct pairwise travel is recomputed here independently.
            elif _intervals_overlap(left["start"], left["end"], right["start"], right["end"]):
                if left["kind"] != "busy" or right["kind"] != "busy":
                    errors.append(f"「{left['title']}」与「{right['title']}」时间重叠")
                continue
            if not model.travel_enabled:
                continue
            if left["end"] <= right["start"]:
                earlier, later = left, right
            else:
                earlier, later = right, left
            required, reason = _travel_required(
                True, model.travel, earlier.get("location"), later.get("location")
            )
            gap = later["start"] - earlier["end"]
            if reason is not None or required is None:
                errors.append(
                    f"「{earlier['title']}」到「{later['title']}」通勤未知或地点缺失（未假设瞬移）"
                )
            elif gap < required:
                errors.append(
                    f"「{earlier['title']}」到「{later['title']}」通勤需 {required} 分钟，只剩 {gap} 分钟"
                )

    # Per-task locked blocks, split choices, segment numbering and finish.
    for task_id, task in tasks.items():
        task_blocks = by_task.get(task_id, [])
        # Segment numbering must follow chronological order 1..N.
        task_blocks_sorted = sorted(
            task_blocks,
            key=lambda b: (
                tm.parse_aware_iso(b.get("start")) if b.get("start") else 0,
                int(b.get("segment") or 0),
            ),
        )
        for index, block in enumerate(task_blocks_sorted, start=1):
            if block.get("segment") != index:
                errors.append(f"任务 {task_id} 段编号不连续：期望 {index}，实际 {block.get('segment')}")
            if "segment_count" in block and block.get("segment_count") != len(task_blocks_sorted):
                errors.append(f"任务 {task_id} segment_count 与块数不一致")
            if block.get("block_id") != f"{task_id}:{block.get('segment')}":
                errors.append(f"任务 {task_id} block_id 与段号不一致")
        locked_blocks = [block for block in task_blocks if block.get("locked")]
        variable_blocks = [block for block in task_blocks if not block.get("locked")]
        try:
            locked_actual = sorted(
                (
                    tm.parse_aware_iso(block["start"]),
                    tm.parse_aware_iso(block["end"]),
                )
                for block in locked_blocks
            )
        except (ValueError, KeyError):
            locked_actual = []
        locked_expected = sorted(
            (locked["start"], locked["end"]) for locked in task.get("locked_jobs") or []
        )
        if locked_actual != locked_expected:
            errors.append(f"任务 {task_id} 的锁定块被移动、遗漏或重复")
        try:
            variable_durations = sorted(
                tm.parse_aware_iso(block["end"]) - tm.parse_aware_iso(block["start"])
                for block in variable_blocks
            )
        except (ValueError, KeyError):
            variable_durations = []
        options = [sorted(int(x) for x in option) for option in task.get("chunk_options") or []]
        if variable_durations not in options:
            errors.append(f"任务 {task_id} 的剩余工作段时长不属于任何已枚举拆分：{variable_durations}")
        try:
            total_actual = sum(
                tm.parse_aware_iso(block["end"]) - tm.parse_aware_iso(block["start"])
                for block in task_blocks
            )
        except (ValueError, KeyError):
            total_actual = -1
        if total_actual != task["total_minutes"]:
            errors.append(f"任务 {task_id} 安排的总分钟 {total_actual} 不等于总估时 {task['total_minutes']}")
        if sum(variable_durations) != task["remaining_minutes"]:
            errors.append(f"任务 {task_id} 可变段合计不等于剩余工时")

    # Dependencies are all-to-all precedence: successor starts after every
    # predecessor segment ends.
    ends_by_task: dict[str, int] = {}
    for task_id, task_blocks in by_task.items():
        ends = []
        for block in task_blocks:
            try:
                ends.append(tm.parse_aware_iso(block.get("end")))
            except ValueError:
                pass
        ends_by_task[task_id] = max(ends) if ends else 0
    for task_id, task in tasks.items():
        for dep in task.get("depends_on") or []:
            if dep not in tasks:
                errors.append(f"任务 {task_id} 依赖不存在的前置任务 {dep}")
                continue
            predecessor_end = ends_by_task.get(dep, 0)
            for block in by_task.get(task_id, []):
                try:
                    start = tm.parse_aware_iso(block.get("start"))
                except ValueError:
                    continue
                if start < predecessor_end:
                    errors.append(
                        f"任务 {task_id} 的开始 {block.get('start')} 早于前置任务 {dep} 完成 {tm.iso_text(predecessor_end)}"
                    )

    finish = max([tm.ceil_grid(model.now, grid), *tonight_ends])
    return {
        "ok": not errors,
        "errors": errors,
        "computed_finish_minutes": finish,
        "computed_finish": tm.iso_text(finish),
        "planned_tasks": len(tasks),
        "planned_blocks": len(blocks),
    }


def verify_m2_result(
    model: M2Model,
    result: dict[str, Any],
    *,
    stop: dict[str, Any] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    status = result.get("status")
    proof = result.get("proof")
    blocks = result.get("blocks") or []
    incomplete = bool(model.incomplete_reasons)
    if status not in {"feasible", "infeasible", "unknown"}:
        errors.append(f"未知 M2 求解状态：{status}")
    if status == "feasible":
        detail = verify_m2_schedule(model, blocks, stop=stop)
        errors.extend(detail["errors"])
        computed = detail["computed_finish_minutes"]
        if computed is not None and result.get("finish_minutes") != computed:
            errors.append(f"返回最早收工 {result.get('finish_minutes')} 与重算 {computed} 不一致")
        if proof == "exhaustive_grid":
            if incomplete:
                errors.append("拆分枚举未穷尽时不能标记 exhaustive_grid")
            if result.get("optimal") is not True:
                errors.append("穷举完成的可行解应 optimal=true")
        elif proof == "lower_bound":
            if result.get("optimal") is not True:
                errors.append("达到下界的可行解应 optimal=true")
        elif proof == "timeout":
            if result.get("optimal") is not False:
                errors.append("超时可行解应 optimal=false")
        elif proof == "model_truncated":
            if not incomplete:
                errors.append("模型完整时不应标记 model_truncated")
            if result.get("optimal") is not False:
                errors.append("model_truncated 可行解应 optimal=false")
        else:
            errors.append(f"未知可行 proof：{proof}")
    else:
        if blocks:
            errors.append(f"{status} 结果不应带 blocks")
        if status == "infeasible":
            if proof == "fixed_conflict":
                if not model.fixed_conflicts and not result.get("locked_conflicts"):
                    errors.append("fixed_conflict 缺少可复查的固定冲突")
            elif proof == "exhaustive_grid":
                if incomplete:
                    errors.append("拆分枚举未穷尽时不能证明无解")
            else:
                errors.append(f"无解必须带 exhaustive_grid 或 fixed_conflict 证明，实际 {proof}")
        elif status == "unknown":
            if proof == "timeout":
                pass
            elif proof == "model_truncated":
                if not incomplete:
                    errors.append("模型完整时 unknown 不能标记 model_truncated")
            else:
                errors.append(f"unknown 的 proof 不正确：{proof}")
    return {
        "ok": not errors,
        "errors": errors,
        "checked_status": status,
        "checked_blocks": len(blocks),
    }


def assert_valid_m2(
    model: M2Model,
    result: dict[str, Any],
    *,
    stop: dict[str, Any] | None = None,
) -> dict[str, Any]:
    verdict = verify_m2_result(model, result, stop=stop)
    if not verdict["ok"]:
        raise M2VerificationError(verdict["errors"])
    return verdict
