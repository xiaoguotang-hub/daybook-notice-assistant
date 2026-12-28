"""M2 candidate solving, verification and stress-test orchestration."""
from __future__ import annotations

import copy
from typing import Any

from .input import ValidationError
from .m2_explain import compare_candidates
from .m2_model import M2Model, build_m2_model
from .m2_solver import M2SolveOptions, STRATEGIES, STRATEGY_META, solve_m2
from .m2_verify import verify_m2_result
from . import timeutil as tm

M2_PREVIEW_OPTIONS = M2SolveOptions(max_nodes=120_000, time_limit_s=0.8)
M2_STRESS_OPTIONS = M2SolveOptions(max_nodes=40_000, time_limit_s=0.3)


def candidate_entry(
    result: dict[str, Any],
    strategy: str,
    verification: dict[str, Any],
) -> dict[str, Any]:
    item = copy.deepcopy(result)
    item["id"] = strategy
    item["label"] = STRATEGY_META[strategy]["label"]
    item["description"] = STRATEGY_META[strategy]["description"]
    item["verification"] = verification
    return item


def build_candidates(
    raw: dict[str, Any],
    *,
    expand_recurrences_flag: bool = False,
    days: int = 7,
    options: M2SolveOptions | None = None,
    stop: dict[str, Any] | None = None,
) -> tuple[M2Model, list[dict[str, Any]], dict[str, Any]]:
    """Build model and return verified earliest/buffer candidates."""
    options = options or M2_PREVIEW_OPTIONS
    model = build_m2_model(
        raw,
        expand_recurrences_flag=expand_recurrences_flag,
        days=days,
    )
    candidates: dict[str, dict[str, Any]] = {}
    for strategy in STRATEGIES:
        result = solve_m2(model, strategy=strategy, options=options, stop=stop)
        verification = verify_m2_result(model, result, stop=stop)
        if not verification["ok"]:
            raise RuntimeError(
                f"M2 candidate verification failed ({strategy}): " + "; ".join(verification["errors"])
            )
        candidates[strategy] = candidate_entry(result, strategy, verification)
    comparison = compare_candidates(candidates["earliest_finish"], candidates["deadline_buffer"])
    return model, [candidates[strategy] for strategy in STRATEGIES], comparison


def _strip_candidate_extras(result: dict[str, Any]) -> dict[str, Any]:
    core = copy.deepcopy(result)
    for key in ("id", "label", "description", "verification"):
        core.pop(key, None)
    return core


def _first_movable_start(baseline: dict[str, Any]) -> tuple[str | None, int | None]:
    candidates = [block for block in baseline.get("blocks", []) if not block.get("locked")]
    if not candidates:
        return None, None
    first = min(candidates, key=lambda block: (block["start_minute"], block["block_id"]))
    return str(first["task_id"]), int(first["start_minute"])


def _stress_raw(
    raw: dict[str, Any],
    model: M2Model,
    baseline: dict[str, Any],
    scenario_id: str,
) -> dict[str, Any]:
    data = copy.deepcopy(raw)
    raw_by_id = {
        str(task.get("id")): task
        for task in data.get("tasks", [])
        if isinstance(task, dict)
    }
    if scenario_id == "estimate_plus_15":
        for task in model.tasks:
            if task.get("fixed_start") is not None or task.get("pinned_window"):
                continue
            raw_task = raw_by_id.get(task["id"])
            if raw_task is None:
                continue
            new_total = int(task["total_minutes"]) + 15
            raw_task["estimated_minutes"] = new_total
            split = task.get("split_spec") or {}
            if split.get("legacy"):
                # Allow one additional 15-minute remainder segment while
                # keeping the original chunk size as the natural maximum.
                raw_task["min_chunk_minutes"] = int(task["chunk_minutes"])
                raw_task["max_chunk_minutes"] = min(1440, max(int(task["chunk_minutes"]), new_total))
                raw_task["max_chunks"] = max(1, int(task["chunk_count"])) + 1
                raw_task["splittable"] = True
            else:
                raw_task["min_chunk_minutes"] = split.get("min_chunk_minutes", model.grid)
                raw_task["max_chunk_minutes"] = split.get("max_chunk_minutes", max(model.grid, new_total))
                raw_task["max_chunks"] = split.get("max_chunks", max(1, int(task.get("chunk_count", 1))))
                raw_task["splittable"] = bool(split.get("splittable", True))
        return data
    if scenario_id == "temporary_busy_30":
        today = tm.local_date(model.now)
        chosen: int | None = None
        for window in model.available:
            if window["end"] <= model.now:
                continue
            start = tm.ceil_grid(max(window["start"], model.now), model.grid)
            if tm.local_date(start) == today and start + 30 <= window["end"]:
                chosen = start
                break
        if chosen is None:
            chosen = tm.ceil_grid(model.now, model.grid)
        data.setdefault("busy", []).append(
            {
                "id": "stress:busy30",
                "title": "压力情景：临时占用 30 分钟",
                "start": tm.iso_text(chosen),
                "end": tm.iso_text(chosen + 30),
                "kind": "stress",
            }
        )
        return data
    if scenario_id == "delay_next_30":
        task_id, first_start = _first_movable_start(baseline)
        raw_task = raw_by_id.get(task_id) if task_id else None
        if raw_task is not None and first_start is not None:
            current = raw_task.get("release_at")
            try:
                current_abs = tm.parse_aware_iso(current) if current else 0
            except ValueError:
                current_abs = 0
            raw_task["release_at"] = tm.iso_text(max(current_abs, first_start + 30))
        return data
    raise ValueError(f"unknown stress scenario: {scenario_id}")


def stress_report(
    raw: dict[str, Any],
    model: M2Model,
    baseline: dict[str, Any],
    *,
    days: int = 7,
    options: M2SolveOptions | None = None,
) -> dict[str, Any]:
    """Three named deterministic stress scenarios, re-solved and verified."""
    options = options or M2_STRESS_OPTIONS
    specs = [
        ("estimate_plus_15", "剩余估时各 +15 分钟"),
        ("temporary_busy_30", "今晚首个可用时段临时占用 30 分钟"),
        ("delay_next_30", "最早候选的首个未锁定工作段晚开始 30 分钟"),
    ]
    scenarios: list[dict[str, Any]] = []
    feasible_count = infeasible_count = unknown_count = 0
    for scenario_id, label in specs:
        item: dict[str, Any] = {
            "id": scenario_id,
            "label": label,
            "status": "unknown",
            "feasible": None,
            "proof": None,
            "optimal": False,
            "finish_local": None,
            "verified": False,
            "message": "",
        }
        try:
            variant_raw = _stress_raw(raw, model, baseline, scenario_id)
            variant_model = build_m2_model(
                variant_raw,
                expand_recurrences_flag=False,
                days=days,
            )
            result = solve_m2(variant_model, strategy="earliest_finish", options=options)
            verification = verify_m2_result(variant_model, result)
            item.update(
                {
                    "status": result["status"],
                    "proof": result["proof"],
                    "optimal": bool(result.get("optimal")),
                    "finish_local": result.get("finish_local"),
                    "verified": verification["ok"],
                    "metrics": result.get("metrics"),
                }
            )
            if not verification["ok"]:
                raise RuntimeError("; ".join(verification["errors"]))
            if result["status"] == "feasible":
                feasible_count += 1
                item["feasible"] = True
                item["message"] = f"找到可行安排（{result.get('finish_local')} 最早收工{'' if result.get('optimal') else '，未证最早'}）"
            elif result["status"] == "infeasible":
                infeasible_count += 1
                item["feasible"] = False
                item["message"] = "在这些约束下排不下"
            else:
                unknown_count += 1
                item["feasible"] = None
                item["message"] = "计算未完成，不能当作可行或无解"
        except ValidationError as exc:
            # A stress variant can make a user split rule impossible; this is a
            # transparent "not feasible under split rule", not a crash.
            infeasible_count += 1
            item.update(
                {
                    "status": "infeasible",
                    "feasible": False,
                    "proof": "split_rule_stress",
                    "verified": False,
                    "message": "；".join(error.get("message", "") for error in exc.errors[:2]),
                }
            )
        except Exception as exc:  # keep the preview usable if a variant fails
            unknown_count += 1
            item.update(
                {
                    "status": "unknown",
                    "feasible": None,
                    "proof": "stress_error",
                    "message": f"压力情景计算未完成：{type(exc).__name__}",
                }
            )
        scenarios.append(item)
    total = len(specs)
    if feasible_count == total:
        summary = f"{feasible_count}/{total} 个压力情景仍找到可行安排；这是逐项压力样例，不是成功概率。"
    elif feasible_count == 0:
        summary = f"0/{total} 个压力情景找到可行安排；仍需看各情景是排不下还是未算完。"
    else:
        summary = f"{feasible_count}/{total} 个压力情景仍找到可行安排；其余为排不下或未算完，这不是成功概率。"
    return {
        "scenarios": scenarios,
        "total": total,
        "feasible_count": feasible_count,
        "infeasible_count": infeasible_count,
        "unknown_count": unknown_count,
        "summary": summary,
        "note": "压力情景逐项重新求解并校验；未知估时、资料缺口和未证明最优不当作可行或零。",
    }
