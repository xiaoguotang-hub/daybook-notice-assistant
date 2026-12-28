"""M2 conflict witnesses, stop evaluation and verified repairs (read-only)."""
from __future__ import annotations

import copy
from datetime import date
from typing import Any

from .explain import make_stop_constraint
from .m2_model import M2Model
from .m2_solver import M2SolveOptions, solve_m2
from . import timeutil as tm


def _busy_conflict_witness(model: M2Model, task: dict[str, Any], stop: dict[str, Any] | None) -> dict[str, Any] | None:
    for locked in task.get("locked_jobs") or []:
        for busy in model.busy:
            overlap = tm.overlap_minutes(locked["start"], locked["end"], busy["start"], busy["end"])
            if overlap > 0:
                return {
                    "kind": "locked_overlap",
                    "a_id": locked["id"],
                    "a_title": task["title"],
                    "b_id": busy["id"],
                    "b_title": busy["title"],
                    "blocking_ids": [locked["id"], busy["id"]],
                    "overlap_minutes": overlap,
                    "message": f"锁定工作「{task['title']}」与固定安排「{busy['title']}」重叠 {overlap} 分钟，双方都不可移动。",
                }
        if stop and tm.overlap_minutes(locked["start"], locked["end"], stop["start"], stop["end"]) > 0:
            return {
                "kind": "fixed_work_block",
                "task_id": task["id"],
                "title": task["title"],
                "message": f"「{task['title']}」已锁定的工作块被收工限制挡住；锁定块不能移动。",
            }
    return None


def travel_message(example):
    a, b = example["origin"], example["destination"]
    before, after = example["before"], example["after"]
    if not a or not b:
        return f"请补充「{before if not a else after}」的地点，才能判断能否按时到达。"
    need, gap = example["required"], example["gap"]
    if need is None:
        return f"「{before}」到「{after}」缺少从{a}到{b}的路线，没有假设可以瞬移。"
    leave = tm.local_clock_text(example["departure"])
    arrive = tm.local_clock_text(example["arrival"])
    return (f"例如「{before}」{leave} 结束，接着 {arrive} 开始「{after}」，"
            f"从{a}到{b}需 {need} 分钟，间隔只有 {gap} 分钟，差 {need-gap} 分钟。")


def build_m2_conflicts(
    model: M2Model,
    *,
    result: dict[str, Any] | None = None,
    stop: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if model.fixed_conflicts:
        return [dict(item) for item in model.fixed_conflicts[:4]]
    conflicts: list[dict[str, Any]] = []
    tasks_by_id = {task["id"]: task for task in model.tasks}
    blocked = list((result or {}).get("blocked_tasks") or [])
    for blocked_task in blocked:
        task = tasks_by_id.get(blocked_task.get("task_id"))
        if task is None:
            continue
        witness = _busy_conflict_witness(model, task, stop)
        if witness is not None:
            conflicts.append(witness)
            continue
        reason = blocked_task.get("reason")
        if reason == "resource_unavailable":
            names = [
                f"「{model.resources[rid]['name']}」"
                for rid in task.get("resources") or []
                if rid in model.resources
            ]
            conflicts.append(
                {
                    "kind": "resource_unavailable",
                    "task_id": task["id"],
                    "title": task["title"],
                    "resource_ids": list(task.get("resources") or []),
                    "message": (
                        f"「{task['title']}」需要独占资源 {'、'.join(names) or '（未命名）'}；"
                        "在当前资源开放时段、任务时长和截止前，找不到资源可用且连续的一段。"
                    ),
                }
            )
        elif blocked_task.get("travel"):
            example = blocked_task["travel"]
            conflicts.append(dict(kind=reason, task_id=task["id"], title=task["title"],
                                  travel=example, message=travel_message(example)))
        elif reason == "travel_unknown":
            conflicts.append(
                {
                    "kind": "travel_unknown",
                    "task_id": task["id"],
                    "title": task["title"],
                    "message": (
                        f"「{task['title']}」附近的地点/通勤信息不完整：未填写地点或未提供对应地点对通勤分钟，"
                        "没有假设可以瞬移。"
                    ),
                }
            )
        elif reason in {"locked_after_deadline", "locked_collision", "locked_in_past"}:
            conflicts.append(
                {
                    "kind": "fixed_work_block",
                    "task_id": task["id"],
                    "title": task["title"],
                    "message": f"「{task['title']}」的锁定块无法放入当前截止/固定安排（锁定块不移动）。",
                }
            )
        else:
            min_chunk = task.get("split_spec", {}).get("min_chunk_minutes", task.get("chunk_minutes", 15))
            conflicts.append(
                {
                    "kind": "contiguous_window",
                    "task_id": task["id"],
                    "title": task["title"],
                    "required": int(min_chunk or 15),
                    "best_free": 0,
                    "unplaced_work_minutes": int(task.get("remaining_minutes", task.get("total_minutes", 0))),
                    "message": (
                        f"「{task['title']}」需要在截止前放下约 {task.get('remaining_minutes', task.get('total_minutes', 0))} 分钟工作"
                        f"（单段至少 {min_chunk} 分钟），但可用空档、固定安排、资源和依赖限制下没有合法工作段。"
                    ),
                }
            )
    # Only report directions that the search actually attempted.
    if not conflicts and (result or {}).get("travel_examples"):
        examples = result["travel_examples"]
        kind = "travel_unknown" if "travel_unknown" in examples else "travel_insufficient"
        example = examples[kind]
        conflicts.append(dict(kind=kind, travel=example, message=travel_message(example)))
    if not conflicts and model.tasks:
        bits = []
        if stop:
            bits.append(f"在 {stop['at']} 收工的额外限制下")
        if model.resources:
            bits.append("独占资源")
        if model.travel_enabled:
            bits.append("地点/通勤")
        if any(task.get("depends_on") for task in model.tasks):
            bits.append("前置依赖")
        if any(task.get("split_spec", {}).get("splittable") for task in model.tasks):
            bits.append("可拆段的选择")
        conflicts.append(
            {
                "kind": "capacity",
                "message": (
                    ("必做事项" + ("、".join(bits) if bits else "在截止与可用时段"))
                    + "的共同约束下无法全部放下；没有缩短工时、拆开不可拆任务或越过锁定块。"
                ),
            }
        )
    return conflicts[:4]


def baseline_only_evaluation(model: M2Model, baseline: dict[str, Any]) -> dict[str, Any]:
    if baseline["status"] == "feasible":
        feasible: bool | None = True
        extend: int | None = 0
    elif baseline["status"] == "infeasible":
        feasible = False
        extend = None
    else:
        feasible = None
        extend = None
    conflicts = (
        build_m2_conflicts(model, result=baseline, stop=None)
        if baseline["status"] in {"infeasible", "unknown"}
        else []
    )
    return {
        "stop": None,
        "baseline": baseline,
        "proposal": baseline,
        "conflicts": conflicts,
        "repairs": [],
        "requested": {
            "date": None,
            "at": None,
            "stop_at": None,
            "stop_minute": None,
            "feasible": feasible,
            "status": baseline["status"],
            "proof": baseline["proof"],
            "optimal": bool(baseline.get("optimal")),
            "finish": baseline.get("finish"),
            "finish_local": baseline.get("finish_local"),
            "extend_minutes": extend,
            "allowed_to_relax_stop": None,
            "fully_free": None,
            "fixed_after_stop": [],
        },
    }


def evaluate_m2_stop(
    model: M2Model,
    *,
    stop_day: date | str,
    at: str,
    baseline: dict[str, Any] | None = None,
    strategy: str = "earliest_finish",
    options: M2SolveOptions | None = None,
) -> dict[str, Any]:
    stop = make_stop_constraint(stop_day, at)
    baseline = baseline or solve_m2(model, strategy=strategy, options=options)
    proposal = solve_m2(model, strategy=strategy, stop=stop, options=options)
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
    conflicts = (
        build_m2_conflicts(model, result=proposal, stop=stop)
        if proposal["status"] in {"infeasible", "unknown"}
        else []
    )
    repairs: list[dict[str, Any]] = []
    if proposal["status"] == "infeasible" and baseline["status"] == "feasible" and baseline.get("optimal"):
        finish = baseline["finish_minutes"]
        if tm.local_date(finish) == tm.local_date(stop["start"]) and finish > stop["start"]:
            at_text = tm.local_clock_text(finish)
            new_stop = make_stop_constraint(tm.local_date(finish), at_text)
            verification = solve_m2(model, strategy=strategy, stop=new_stop, options=options)
            if verification["status"] == "feasible":
                repairs.append(
                    {
                        "op": "stop_work",
                        "date": tm.local_date(finish).isoformat(),
                        "at": at_text,
                        "extra_minutes": int(finish - stop["start"]),
                        "verified": True,
                        "earliest_proved": bool(verification.get("optimal") and baseline.get("optimal")),
                        "report_buffer_minutes": model.buffer_minutes,
                        "finish": verification.get("finish"),
                        "label": f"改成 {at_text} 收工",
                        "summary": f"多留 {int(finish - stop['start'])} 分钟即可排下",
                        "kind": "extend_tonight",
                    }
                )
    fixed_after = [
        {
            "id": busy["id"],
            "title": busy["title"],
            "start": tm.iso_text(busy["start"]),
            "end": tm.iso_text(busy["end"]),
            "kind": busy.get("kind", "fixed"),
        }
        for busy in model.busy
        if tm.overlaps(busy["start"], busy["end"], stop["start"], stop["end"])
    ]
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
        "fully_free": not fixed_after,
        "fixed_after_stop": fixed_after,
    }
    return {
        "stop": stop,
        "baseline": baseline,
        "proposal": proposal,
        "requested": requested,
        "conflicts": conflicts,
        "repairs": repairs,
    }


def compare_candidates(earliest: dict[str, Any], buffer: dict[str, Any]) -> dict[str, Any]:
    """Data-derived difference summary for two candidate solutions."""
    result: dict[str, Any] = {
        "candidates": ["earliest_finish", "deadline_buffer"],
        "different": False,
        "summary": "",
        "differences": [],
        "changed_task_ids": [],
        "finish_delta_minutes": None,
        "min_buffer_delta_minutes": None,
    }
    if earliest.get("status") != "feasible" or buffer.get("status") != "feasible":
        result["summary"] = "至少一个候选没有可行解，无法比较两套完整安排。"
        return result

    def task_signature(res: dict[str, Any]) -> dict[str, list[tuple[int, int, bool]]]:
        mapping: dict[str, list[tuple[int, int, bool]]] = {}
        for block in res.get("blocks", []):
            mapping.setdefault(block["task_id"], []).append(
                (int(block["start_minute"]), int(block["end_minute"]), bool(block.get("locked")))
            )
        for values in mapping.values():
            values.sort()
        return mapping

    sig_e = task_signature(earliest)
    sig_b = task_signature(buffer)
    changed = sorted(
        task_id
        for task_id in set(sig_e) | set(sig_b)
        if sig_e.get(task_id) != sig_b.get(task_id)
    )
    finish_delta = int(earliest["finish_minutes"] - buffer["finish_minutes"])
    min_delta = int(
        buffer.get("metrics", {}).get("min_buffer_minutes", 0)
        - earliest.get("metrics", {}).get("min_buffer_minutes", 0)
    )
    result.update(
        {
            "different": bool(changed or earliest["finish_minutes"] != buffer["finish_minutes"]),
            "changed_task_ids": changed,
            "finish_delta_minutes": finish_delta,
            "min_buffer_delta_minutes": min_delta,
        }
    )
    if not result["different"]:
        result["summary"] = "两种策略在当前输入上给出相同安排；没有可比较的差异。"
        return result
    e_finish = earliest["finish_local"]
    b_finish = buffer["finish_local"]
    parts = [
        f"最早收工候选今晚 {e_finish} 收工；先留余量候选今晚 {b_finish} 收工"
        f"（{'晚' if finish_delta < 0 else '早' if finish_delta > 0 else '相同'} {abs(finish_delta)} 分钟）"
    ]
    parts.append(
        f"最紧任务余量从 {earliest.get('metrics', {}).get('min_buffer_minutes', 0)} 分钟"
        f"变为 {buffer.get('metrics', {}).get('min_buffer_minutes', 0)} 分钟"
    )
    if changed:
        parts.append("需改变安排的事项：" + "、".join(changed))
    result["summary"] = "；".join(parts) + "。"
    result["differences"] = [
        {"task_id": task_id, "earliest": sig_e.get(task_id, []), "buffer": sig_b.get(task_id, [])}
        for task_id in changed
    ]
    return result
