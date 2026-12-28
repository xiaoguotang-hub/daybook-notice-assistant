"""Read-only preview service and HTTP-ready response assembly for M1b."""
from __future__ import annotations

import copy
import time as _time
from datetime import date, datetime
from typing import Any

from notice_app import __version__

from .acceptance import load_acceptance
from .explain import (
    build_conflicts,
    build_explanation,
    evaluate_stop,
    tight_items,
)
from .input import (
    NormalizedInput,
    ValidationError,
    apply_scenario,
    normalize_input,
)
from .m2_explain import (
    baseline_only_evaluation as m2_baseline_only_evaluation,
    evaluate_m2_stop,
)
from .m2_model import M2Model, build_m2_model, has_m2_features
from .m2_service import (
    M2_PREVIEW_OPTIONS,
    M2_STRESS_OPTIONS,
    _strip_candidate_extras as _m2_candidate_core,
    build_candidates,
    stress_report,
)
from .m2_solver import M2SolveOptions, STRATEGY_META
from .m2_verify import verify_m2_result
from .snapshot import (
    GRID_MINUTES,
    build_context,
    default_template,
    map_store,
    validate_durations,
)
from .solver import SolveOptions, solve
from .verify import verify_result
from . import timeutil as tm

PREVIEW_OPTIONS = SolveOptions(max_nodes=120_000, time_limit_s=0.8)
DIAGNOSTIC_OPTIONS = SolveOptions(max_nodes=50_000, time_limit_s=0.3)
SAMPLE_REVISION = "sample-v1"
SAMPLE_UI = {
    "date": "2026-12-28",
    "now": "2026-12-28T18:45:00+08:00",
    "slider": {"min": "19:00", "max": "22:30", "step_minutes": 15},
}


class StaleRevisionError(ValueError):
    def __init__(self, current_revision: str, provided: Any = None):
        self.current_revision = current_revision
        self.provided = provided
        super().__init__("有新通知或任务变化，请重新比较")


def _validation(field: str, code: str, message: str) -> ValidationError:
    return ValidationError([{"field": field, "code": code, "message": message}])


def _request_id(payload: dict[str, Any]) -> str | None:
    value = payload.get("request_id")
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 160:
        raise _validation("request_id", "invalid", "request_id 必须是长度不超过 160 的字符串")
    return value


def _extract_stop(payload: dict[str, Any], default_day: date) -> dict[str, Any] | None:
    errors: list[dict[str, str]] = []
    requests: list[tuple[str, str, str]] = []
    changes = payload.get("changes")
    if changes is None:
        changes = []
    if not isinstance(changes, list):
        raise _validation("changes", "type", "changes 必须是数组")
    for index, change in enumerate(changes):
        field = f"changes[{index}]"
        if not isinstance(change, dict):
            errors.append({"field": field, "code": "type", "message": "每个变更必须是对象"})
            continue
        op = change.get("op")
        if op != "stop_work":
            errors.append(
                {
                    "field": f"{field}.op",
                    "code": "unsupported",
                    "message": "M1 预览只开放 stop_work（今晚收工限制），不执行采用或写入",
                }
            )
            continue
        date_value = change.get("date", default_day.isoformat())
        at_value = change.get("at")
        try:
            day = tm.parse_local_date(date_value, field=f"{field}.date")
            at = tm.clock_text(tm.parse_clock(at_value, field=f"{field}.at"))
            if day != default_day:
                errors.append(
                    {
                        "field": f"{field}.date",
                        "code": "unsupported",
                        "message": "M1 的收工限制只支持计算日当天（今晚），不支持改到其他日期",
                    }
                )
            else:
                requests.append((field, day.isoformat(), at))
        except ValueError as exc:
            errors.append({"field": field, "code": "time_format", "message": str(exc)})
    stop_payload = payload.get("stop")
    if stop_payload is not None:
        field = "stop"
        if isinstance(stop_payload, str):
            at_value, date_value = stop_payload, default_day.isoformat()
        elif isinstance(stop_payload, dict):
            at_value = stop_payload.get("at")
            date_value = stop_payload.get("date", default_day.isoformat())
        else:
            errors.append({"field": field, "code": "type", "message": "stop 必须是 HH:MM 或 {date, at}"})
            at_value = date_value = None
        if at_value is not None or date_value is not None:
            try:
                day = tm.parse_local_date(date_value, field=f"{field}.date")
                at = tm.clock_text(tm.parse_clock(at_value, field=f"{field}.at"))
                if day != default_day:
                    errors.append(
                        {
                            "field": f"{field}.date",
                            "code": "unsupported",
                            "message": "M1 的收工限制只支持计算日当天（今晚），不支持改到其他日期",
                        }
                    )
                else:
                    requests.append((field, day.isoformat(), at))
            except ValueError as exc:
                errors.append({"field": field, "code": "time_format", "message": str(exc)})
    if errors:
        raise ValidationError(errors)
    unique = {(day, at) for _, day, at in requests}
    if len(unique) > 1:
        raise _validation("changes", "conflict", "一次预览只能指定一个收工时间")
    if not requests:
        return None
    _, day, at = requests[0]
    return {"date": day, "at": at}


def _baseline_only_evaluation(
    normalized: NormalizedInput, baseline: dict[str, Any]
) -> dict[str, Any]:
    feasible: bool | None
    if baseline["status"] == "feasible":
        feasible = True
        extend: int | None = 0
    elif baseline["status"] == "infeasible":
        feasible = False
        extend = None
    else:
        feasible = None
        extend = None
    conflicts = (
        build_conflicts(
            normalized,
            stop=None,
            diagnostic_options=DIAGNOSTIC_OPTIONS,
            total_time_s=0.5,
        )
        if baseline["status"] == "infeasible"
        else []
    )
    requested = {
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
    }
    return {
        "stop": None,
        "baseline": baseline,
        "proposal": baseline,
        "requested": requested,
        "conflicts": conflicts,
        "repairs": [],
    }


def _coverage_for_real(normalized: NormalizedInput, mapping: dict[str, Any]) -> dict[str, Any]:
    raw = mapping["raw"]
    missing = mapping["missing"]
    overdue = mapping["overdue"]
    pending = mapping["pending_review"]
    outside = mapping["outside_window"]
    snoozed = mapping["snoozed"]
    unknown_ids = sorted({str(item["task_id"]) for item in missing})
    overdue_ids = sorted({str(item["task_id"]) for item in overdue})
    pending_ids = sorted({str(item["task_id"]) for item in pending})
    outside_ids = sorted({str(item["task_id"]) for item in outside})
    snoozed_ids = sorted({str(item["task_id"]) for item in snoozed})
    excluded = sorted(
        set(unknown_ids) | set(overdue_ids) | set(pending_ids) | set(outside_ids) | set(snoozed_ids)
    )
    return {
        "included": len(normalized.tasks),
        "unknown": len(unknown_ids),
        "overdue": len(overdue_ids),
        "fixed_events": len([item for item in raw["busy"] if item.get("kind") == "event"]),
        "pending_review": len(pending_ids),
        "outside_window": len(outside_ids),
        "excluded": excluded,
        "missing": [dict(item) for item in missing],
        "overdue_items": [dict(item) for item in overdue],
        "pending_review_items": [dict(item) for item in pending],
        "outside_window_items": [dict(item) for item in outside],
        "snoozed_items": [dict(item) for item in snoozed],
        "protected_plans": [dict(item) for item in mapping["protected_plans"]],
        "other_gaps": [dict(item) for item in (mapping.get("other_gaps") or [])],
    }


def _coverage_for_sample(normalized: NormalizedInput) -> dict[str, Any]:
    coverage = normalized.coverage()
    coverage.update(
        {
            "fixed_events": len([item for item in normalized.busy if item.get("kind") == "event"]),
            "pending_review": 0,
            "outside_window": 0,
            "pending_review_items": [],
            "outside_window_items": [],
            "snoozed_items": [],
            "protected_plans": [],
        }
    )
    return coverage


def _merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted((int(a), int(b)) for a, b in intervals if b > a):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _free_minutes(
    available: list[dict[str, Any]],
    busy: list[tuple[int, int]],
    low: int,
    high: int,
) -> int:
    """Upper-bound free minutes of ``available`` inside [low, high) minus busy."""
    if high <= low:
        return 0
    windows = _merge_intervals(
        [
            (max(int(item["start"]), low), min(int(item["end"]), high))
            for item in available
        ]
    )
    blocked = _merge_intervals(
        [(max(a, low), min(b, high)) for a, b in busy]
    )
    total = 0
    for start, end in windows:
        cursor = start
        for block_start, block_end in blocked:
            if block_end <= cursor:
                continue
            if block_start >= end:
                break
            if block_start > cursor:
                total += min(block_start, end) - cursor
            cursor = max(cursor, block_end)
            if cursor >= end:
                break
        if cursor < end:
            total += end - cursor
    return total


def _task_demand(task: dict[str, Any]) -> int:
    if "remaining_minutes" in task:
        return max(0, int(task.get("remaining_minutes") or 0))
    return max(
        0,
        int(task.get("chunk_minutes") or 0) * int(task.get("chunk_count") or 0),
    )


def _shortfall_for(
    normalized: NormalizedInput, tasks: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Estimate missing minutes for an infeasible preview without a stop limit.

    Compares the remaining demand with the free availability inside each
    task's own [release, deadline) window after subtracting fixed busy blocks.
    Resource/travel/split-granularity conflicts are not modelled here, so the
    number is a conservative lower bound on the missing time ("至少还差").
    """
    busy = [(int(item["start"]), int(item["end"])) for item in normalized.busy]
    for task in tasks:
        for locked in task.get("locked_jobs") or []:
            if locked.get("start") is not None and locked.get("end") is not None:
                busy.append((int(locked["start"]), int(locked["end"])))
    now = int(normalized.now)
    required = 0
    local_missing = 0
    unions: list[tuple[int, int]] = []
    for task in tasks:
        need = _task_demand(task)
        if need <= 0:
            continue
        required += need
        deadline = task.get("effective_deadline")
        if deadline is None:
            deadline = task.get("deadline")
        release = task.get("release_at")
        low = max(now, int(release)) if release is not None else now
        high = int(deadline) if deadline is not None else low
        unions.append((low, high))
        capacity = _free_minutes(normalized.available, busy, low, high)
        local_missing += max(0, need - capacity)
    if not required:
        return None
    capacity_union = sum(
        _free_minutes(normalized.available, busy, low, high)
        for low, high in _merge_intervals(unions)
    )
    global_missing = max(0, required - capacity_union)
    minutes = min(required, max(global_missing, local_missing))
    return {
        "minutes": int(minutes),
        "required_minutes": int(required),
        "available_minutes": int(capacity_union),
    }


def _annotate_shortfall(
    explanation: dict[str, Any],
    *,
    status: str,
    classification: str | None,
    has_stop: bool,
    normalized: NormalizedInput,
    tasks: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Surface "缺少多少分钟" for an infeasible preview (never for stop limits)."""
    shortfall = None
    if status == "infeasible" and classification == "infeasible" and not has_stop:
        shortfall = _shortfall_for(normalized, tasks)
    if not shortfall:
        return None
    minutes = int(shortfall["minutes"])
    if minutes > 0:
        headline = str(explanation.get("headline") or "原时限内排不下")
        explanation["headline"] = f"{headline} · 至少还差 {minutes} 分钟"
        reason = str(explanation.get("reason") or "")
        explanation["reason"] = (
            reason
            + f"按当前约束计算，至少还差 {minutes} 分钟可用时间"
            f"（共需 {shortfall['required_minutes']} 分钟，期限内可用空档约"
            f" {shortfall['available_minutes']} 分钟）。"
        )
    explanation["shortfall_minutes"] = minutes
    return shortfall


def _task_summaries(normalized: NormalizedInput) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for task in normalized.tasks:
        result.append(
            {
                "task_id": task["id"],
                "title": task["title"],
                "estimated_minutes": task["chunk_minutes"] * task["chunk_count"],
                "chunk_minutes": task["chunk_minutes"],
                "chunk_count": task["chunk_count"],
                "deadline": task["deadline_iso"],
                "effective_deadline": task["effective_deadline_iso"],
                "buffer_applied": task["buffer_applied"],
                "release_at": tm.iso_text(task["release_at"]) if task.get("release_at") is not None else None,
                "fixed_start": tm.iso_text(task["fixed_start"]) if task.get("fixed_start") is not None else None,
                "fixed_end": tm.iso_text(task["fixed_end"]) if task.get("fixed_end") is not None else None,
                "pinned": bool(task.get("fixed_start") is not None),
                "pinned_window": bool(task.get("pinned_window")),
                "evidence": task.get("evidence", ""),
                "evidence_refs": task.get("evidence_refs", []),
            }
        )
    return result


def _busy_summaries(normalized: NormalizedInput) -> list[dict[str, Any]]:
    return [
        {
            "id": item["id"],
            "title": item["title"],
            "start": tm.iso_text(item["start"]),
            "end": tm.iso_text(item["end"]),
            "kind": item["kind"],
            "source_refs": item.get("source_refs", []),
        }
        for item in normalized.busy
    ]


def _available_summaries(normalized: NormalizedInput) -> list[dict[str, Any]]:
    return [
        {
            "start": tm.iso_text(item["start"]),
            "end": tm.iso_text(item["end"]),
            "sources": list(item.get("sources", [])),
        }
        for item in normalized.available
    ]


def _assess_outcome(
    normalized: NormalizedInput,
    evaluation: dict[str, Any],
    coverage: dict[str, Any],
) -> dict[str, Any]:
    """Merge feasibility, data coverage, tightness and locked conflicts distinctly."""
    baseline = evaluation["baseline"]
    proposal = evaluation["proposal"]
    included = len(normalized.tasks)
    missing_count = coverage["unknown"]
    overdue_count = coverage["overdue"]
    pending_count = coverage.get("pending_review", 0)
    outside_count = coverage.get("outside_window", 0)
    tight = tight_items(normalized, proposal if proposal["status"] == "feasible" else baseline)
    conflicts = evaluation.get("conflicts") or []
    locked = bool(conflicts and conflicts[0].get("kind") == "locked_overlap")
    fixed_conflict = bool(
        locked
        or proposal.get("proof") == "fixed_conflict"
        or baseline.get("proof") == "fixed_conflict"
        or (conflicts and conflicts[0].get("kind") in {"resource_conflict", "travel_conflict", "resource_unavailable"})
    )
    flags: list[str] = []
    if tight:
        flags.append("tight")
    if missing_count:
        flags.append("partial_data")
    if overdue_count:
        flags.append("overdue_present")
    if pending_count:
        flags.append("pending_review")
    if outside_count:
        flags.append("outside_window")
    if fixed_conflict:
        flags.append("fixed_conflict")
    if evaluation.get("requested", {}).get("fixed_after_stop"):
        flags.append("fixed_after_stop")

    if fixed_conflict:
        status, classification, proof = "infeasible", "locked_conflict", "fixed_conflict"
        feasible, optimal = False, False
    elif included == 0:
        if missing_count and overdue_count:
            status, classification, proof = "infeasible", "overdue_and_missing", "overdue_deadline"
            feasible = False
        elif overdue_count:
            status, classification, proof = "infeasible", "overdue", "overdue_deadline"
            feasible = False
        elif missing_count:
            status, classification, proof = "unknown", "missing_data", "insufficient_data"
            feasible = None
        else:
            status, classification, proof = "feasible", "empty", "exhaustive_grid"
            feasible = True
        optimal = status == "feasible"
    elif proposal["status"] == "unknown":
        proof = proposal.get("proof", "timeout")
        classification = "timeout" if proof == "timeout" else "model_truncated" if proof == "model_truncated" else "timeout"
        status = "unknown"
        feasible = None
        optimal = False
    elif proposal["status"] == "feasible":
        status = "feasible"
        proof = proposal["proof"]
        feasible = True
        optimal = bool(proposal.get("optimal"))
        if proof in {"timeout", "model_truncated"}:
            classification = "feasible_unproved"
            flags.append("unproved_optimal")
        elif missing_count:
            classification = "partial_feasible"
        elif overdue_count:
            classification = "feasible_with_overdue"
        elif pending_count:
            classification = "partial_feasible"
        elif tight:
            classification = "feasible_tight"
        else:
            classification = "feasible"
    else:
        status, feasible, optimal = "infeasible", False, False
        proof = proposal["proof"]
        if locked or proof == "fixed_conflict":
            classification = "locked_conflict"
        elif baseline["status"] == "feasible" and evaluation.get("stop") is not None:
            classification = "stop_infeasible"
        else:
            classification = "infeasible"
    requested = copy.deepcopy(evaluation.get("requested") or {})
    requested["feasible"] = feasible
    if included == 0:
        requested["status"] = status
        requested["proof"] = proof
        requested["extend_minutes"] = 0 if status == "feasible" else None
        requested["finish"] = (
            tm.iso_text(tm.ceil_grid(normalized.now, normalized.grid))
            if status == "feasible"
            else None
        )
        requested["finish_local"] = (
            tm.local_clock_text(tm.ceil_grid(normalized.now, normalized.grid))
            if status == "feasible"
            else None
        )
    return {
        "status": status,
        "classification": classification,
        "proof": proof,
        "optimal": optimal,
        "feasible": feasible,
        "requested": requested,
        "tight_items": tight,
        "is_tight": bool(tight),
        "flags": flags,
        "data_complete": missing_count == 0 and pending_count == 0,
    }


def _context_warnings_real(
    coverage: dict[str, Any],
    mapping: dict[str, Any] | None,
    *,
    availability_was_supplied: bool,
) -> list[str]:
    warnings: list[str] = []
    if not availability_was_supplied:
        warnings.append("默认可用时段是未确认模板；请按真实空闲时间修改后再作决定。")
    else:
        warnings.append("可用时段是本次沙盘的临时输入，仅用于只读试算，不写入正式日程。")
    warnings.append("只读预览：不改正式库、不调模型、不触发同步，也不改提醒或官方时间。")
    if coverage.get("pending_review", 0):
        warnings.append(f"另有 {coverage['pending_review']} 项通知待核对，未计入结论。")
    if coverage.get("outside_window", 0):
        bound_passed = any(
            item.get("reason") == "prep_bound_passed"
            for item in coverage.get("outside_window_items", [])
        )
        warnings.append(
            f"另有 {coverage['outside_window']} 项超出 7 天视窗"
            + ("或原日程开始前已无空档" if bound_passed else "")
            + "，不作完成保证。"
        )
    if mapping:
        for text in mapping.get("warnings") or []:
            if text not in warnings:
                warnings.append(str(text))
        recurrence_report = mapping.get("recurrence_report") or {}
        if recurrence_report.get("virtual_created"):
            warnings.append(
                f"已虚拟展开 {recurrence_report['virtual_created']} 个重复实例（只读，不生成正式任务）；"
                f"已有正式实例去重跳过 {recurrence_report.get('deduped', 0)} 个。"
            )
        for text in recurrence_report.get("warnings") or []:
            warnings.append(str(text))
        if any(p["reason"] == "adopted" for p in mapping.get("protected_plans", [])):
            warnings.append("已采用的个人计划按分段保留，未重复排程。")
        if any(p["reason"] == "protected_unknown_plan" for p in mapping.get("protected_plans", [])):
            warnings.append("旧个人计划时长未知，已按受保护占位保守处理，未重复计入工时。")
    return warnings


def _alternative_repairs(
    data: dict[str, Any],
    active_id: str,
    stop_request: dict[str, Any] | None,
    proposal_status: str,
    *,
    options: SolveOptions,
) -> list[dict[str, Any]]:
    if stop_request is None or proposal_status != "infeasible":
        return []
    stop_abs = tm.local_minute(
        tm.parse_local_date(stop_request["date"]), tm.parse_clock(stop_request["at"])
    )
    repairs: list[dict[str, Any]] = []
    for scenario in data.get("scenarios", []):
        if scenario["id"] == active_id:
            continue
        try:
            normalized = normalize_input(apply_scenario(data, scenario))
            result = solve(normalized, options=options)
            if result["status"] != "feasible":
                continue
            if result["finish_minutes"] > stop_abs:
                continue
            verification = verify_result(normalized, result)
            if not verification["ok"]:
                continue
        except Exception:
            continue
        repairs.append(
            {
                "op": "scenario",
                "scenario_id": scenario["id"],
                "label": scenario.get("label", scenario["id"]),
                "at": result["finish_local"],
                "finish": result.get("finish"),
                "extra_minutes": 0,
                "verified": True,
                "earliest_proved": bool(result.get("optimal")),
                "report_buffer_minutes": normalized.buffer_minutes,
                "summary": f"换成「{scenario.get('label', scenario['id'])}」：今晚 {result['finish_local']} 就能走",
                "kind": "alternative_scenario",
            }
        )
    return repairs


def _verify_all(
    normalized: NormalizedInput,
    evaluation: dict[str, Any],
    *,
    stop: dict[str, Any] | None,
) -> dict[str, Any]:
    baseline_check = verify_result(normalized, evaluation["baseline"])
    proposal_check = verify_result(normalized, evaluation["proposal"], stop=stop)
    return {
        "ok": bool(baseline_check["ok"] and proposal_check["ok"]),
        "baseline": baseline_check,
        "proposal": proposal_check,
    }


TASK_RULE_KEYS = {
    "estimated_minutes",
    "min_chunk_minutes",
    "max_chunk_minutes",
    "max_chunks",
    "splittable",
    "depends_on",
    "location",
    "resources",
    "preferred_start",
}
M2_TOP_KEYS = (
    "term_start",
    "exam_weeks",
    "weekly_classes",
    "timetable_exceptions",
    "resources",
    "resource_windows",
    "travel_times",
    "travel_enabled",
    "locked_blocks",
    "ics_text",
    "ics_include",
)


def _task_rules_from_payload(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = payload.get("task_rules")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _validation("task_rules", "type", "task_rules 必须是任务 ID 到补录字段的对象")
    errors: list[dict[str, str]] = []
    result: dict[str, dict[str, Any]] = {}
    for task_id, rule in raw.items():
        field = f"task_rules.{task_id}"
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 200:
            errors.append({"field": "task_rules", "code": "key", "message": "task_rules 含无效任务 ID"})
            continue
        if not isinstance(rule, dict):
            errors.append({"field": field, "code": "type", "message": "任务补录字段必须是对象"})
            continue
        unknown = set(rule) - TASK_RULE_KEYS
        if unknown:
            errors.append({"field": field, "code": "unknown", "message": f"未知任务补录字段：{sorted(unknown)[0]}"})
            continue
        if "estimated_minutes" in rule:
            value = rule["estimated_minutes"]
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_080:
                errors.append({"field": f"{field}.estimated_minutes", "code": "range", "message": "总估时必须是 0–10080 的整数分钟"})
                continue
        cleaned = copy.deepcopy(rule)
        result[task_id] = cleaned
    if errors:
        raise ValidationError(errors)
    return result


def _apply_task_rules(
    raw: dict[str, Any],
    mapping: dict[str, Any],
    task_rules: dict[str, dict[str, Any]],
) -> None:
    """Merge M2 task-rule overrides into the real mapped raw snapshot in memory."""
    if not task_rules:
        return
    # A saved work segment remains fixed in time. Apply the same location
    # override in this preview only, leaving course/ICS locations untouched.
    for block in raw.get("busy", []):
        kind, _, key = str(block.get("id", "")).partition(":")
        if kind in {"adopted", "prep"}:
            key = key.rpartition(":")[0]
        elif kind != "protected-plan":
            continue
        location = task_rules.get(key, {}).get("location")
        if isinstance(location, str) and location.strip():
            block["location"] = location.strip()
    raw_by_id = {str(task.get("id")): task for task in raw.get("tasks", []) if isinstance(task, dict)}
    for task_id, rule in task_rules.items():
        raw_task = raw_by_id.get(task_id)
        event_busy = next(
            (
                item
                for item in raw.get("busy", [])
                if isinstance(item, dict) and item.get("id") == f"event:{task_id}"
            ),
            None,
        )
        if raw_task is None and event_busy is not None:
            # Fixed event blocks live in busy, not in raw["tasks"].  Let the
            # same task-rule location feed commute checks (duration still
            # comes from the event duration override, not estimated_minutes).
            if "location" in rule:
                event_busy["location"] = str(rule["location"]).strip()
            continue
        if raw_task is None:
            # A currently missing-estimate must_do task can become included by
            # supplying a positive total estimate in this local preview only.
            missing_index = next(
                (
                    index
                    for index, item in enumerate(mapping.get("missing", []))
                    if item.get("task_id") == task_id and item.get("field") == "estimate"
                ),
                None,
            )
            estimate = rule.get("estimated_minutes")
            if missing_index is None or not isinstance(estimate, int) or estimate <= 0:
                continue
            missing_item = mapping["missing"].pop(missing_index)
            deadline = missing_item.get("deadline")
            if not deadline:
                continue
            new_task: dict[str, Any] = {
                "id": task_id,
                "title": missing_item.get("title") or task_id,
                "deadline": deadline,
                "chunk_minutes": estimate,
                "chunk_count": 1,
                "release_at": None,
                "evidence": "",
                "evidence_refs": [],
            }
            plan_at = missing_item.get("plan_at")
            if plan_at:
                try:
                    plan_start = tm.parse_aware_iso(plan_at)
                except ValueError:
                    plan_start = None
                if plan_start is not None:
                    new_task["fixed_start"] = tm.iso_text(plan_start)
                    new_task["fixed_end"] = tm.iso_text(plan_start + estimate)
                    new_task["buffer_applies"] = True
                    mapping["protected_plans"] = [
                        item for item in mapping.get("protected_plans", []) if item.get("task_id") != task_id
                    ]
                    raw["busy"] = [
                        item for item in raw.get("busy", []) if item.get("id") != f"protected-plan:{task_id}"
                    ]
            new_task.update(copy.deepcopy(rule))
            raw["tasks"].append(new_task)
            raw_by_id[task_id] = new_task
            mapping.setdefault("included_meta", {})[task_id] = {
                "task_id": task_id,
                "title": new_task["title"],
                "deadline": deadline,
                "estimate_minutes": estimate,
                "mapped_as": "m2_task_rule_estimate",
            }
            continue
        estimate = rule.get("estimated_minutes") if "estimated_minutes" in rule else None
        if estimate == 0:
            # Zero is unknown, never zero work: exclude this preview copy from
            # modeling and expose it as an estimate gap.
            raw["tasks"] = [task for task in raw.get("tasks", []) if task.get("id") != task_id]
            raw_by_id.pop(task_id, None)
            mapping.setdefault("included_meta", {}).pop(task_id, None)
            mapping.setdefault("missing", []).append(
                {
                    "task_id": task_id,
                    "title": raw_task.get("title") or task_id,
                    "field": "estimate",
                    "reason": "estimate_missing",
                    "message": "本次临时补录把估时设为 0，仍按未知处理，不当作零工时",
                    "deadline": raw_task.get("deadline"),
                }
            )
            continue
        for key, value in rule.items():
            raw_task[key] = copy.deepcopy(value)


def _m2_task_summaries(model: M2Model) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for task in model.tasks:
        spec = task.get("split_spec") or {}
        result.append(
            {
                "task_id": task["id"],
                "title": task["title"],
                "estimated_minutes": task["total_minutes"],
                "remaining_minutes": task["remaining_minutes"],
                "chunk_minutes": task["chunk_minutes"],
                "chunk_count": task["chunk_count"],
                "deadline": task["deadline_iso"],
                "effective_deadline": task["effective_deadline_iso"],
                "buffer_applied": task["buffer_applied"],
                "release_at": tm.iso_text(task["release_at"]) if task.get("release_at") is not None else None,
                "fixed_start": tm.iso_text(task["fixed_start"]) if task.get("fixed_start") is not None else None,
                "fixed_end": tm.iso_text(task["fixed_end"]) if task.get("fixed_end") is not None else None,
                "pinned": bool(task.get("fixed_start") is not None),
                "pinned_window": bool(task.get("pinned_window")),
                "evidence": task.get("evidence", ""),
                "evidence_refs": task.get("evidence_refs", []),
                "virtual": bool(task.get("virtual")),
                "series_key": task.get("series_key"),
                "source_task_id": task.get("source_task_id"),
                "location": task.get("location"),
                "resources": list(task.get("resources") or []),
                "depends_on": list(task.get("depends_on") or []),
                "split_spec": {
                    "legacy": bool(spec.get("legacy")),
                    "splittable": bool(spec.get("splittable")),
                    "min_chunk_minutes": spec.get("min_chunk_minutes"),
                    "max_chunk_minutes": spec.get("max_chunk_minutes"),
                    "max_chunks": spec.get("max_chunks"),
                    "locked_chunks": spec.get("locked_chunks", len(task.get("locked_jobs") or [])),
                    "variant_count": len(task.get("chunk_options") or []),
                },
                "chunk_options": [list(option) for option in task.get("chunk_options") or []],
                "locked_jobs": [
                    {
                        "id": job["id"],
                        "start": tm.iso_text(job["start"]),
                        "end": tm.iso_text(job["end"]),
                        "locked": True,
                    }
                    for job in task.get("locked_jobs") or []
                ],
            }
        )
    return result


def _m2_busy_summaries(model: M2Model) -> list[dict[str, Any]]:
    return [
        {
            "id": item["id"],
            "title": item["title"],
            "start": tm.iso_text(item["start"]),
            "end": tm.iso_text(item["end"]),
            "kind": item["kind"],
            "location": item.get("location"),
            "resources": list(item.get("resources") or []),
            "source_refs": item.get("source_refs", []),
        }
        for item in model.busy
    ]


def _m2_coverage(model: M2Model, mapping: dict[str, Any] | None) -> dict[str, Any]:
    base_cov = model.base.coverage()
    missing: list[dict[str, Any]] = [dict(item) for item in base_cov.get("missing", [])]
    overdue: list[dict[str, Any]] = [dict(item) for item in base_cov.get("overdue_items", [])]
    seen_missing = {(item.get("task_id"), item.get("field"), item.get("reason")) for item in missing}
    seen_overdue = {item.get("task_id") for item in overdue}
    pending: list[dict[str, Any]] = []
    outside: list[dict[str, Any]] = []
    snoozed: list[dict[str, Any]] = []
    protected: list[dict[str, Any]] = []
    if mapping is not None:
        for item in mapping.get("missing", []):
            key = (item.get("task_id"), item.get("field"), item.get("reason"))
            if key not in seen_missing:
                missing.append(dict(item))
                seen_missing.add(key)
        for item in mapping.get("overdue", []):
            if item.get("task_id") not in seen_overdue:
                overdue.append(dict(item))
                seen_overdue.add(item.get("task_id"))
        pending = [dict(item) for item in mapping.get("pending_review", [])]
        outside = [dict(item) for item in mapping.get("outside_window", [])]
        snoozed = [dict(item) for item in mapping.get("snoozed", [])]
        protected = [dict(item) for item in mapping.get("protected_plans", [])]
    unknown_ids = sorted({str(item.get("task_id")) for item in missing if item.get("task_id")})
    overdue_ids = sorted({str(item.get("task_id")) for item in overdue if item.get("task_id")})
    pending_ids = sorted({str(item.get("task_id")) for item in pending if item.get("task_id")})
    outside_ids = sorted({str(item.get("task_id")) for item in outside if item.get("task_id")})
    snoozed_ids = sorted({str(item.get("task_id")) for item in snoozed if item.get("task_id")})
    excluded = sorted(
        set(unknown_ids) | set(overdue_ids) | set(pending_ids) | set(outside_ids) | set(snoozed_ids)
    )
    return {
        "included": len(model.tasks),
        "unknown": len(unknown_ids),
        "overdue": len(overdue_ids),
        "fixed_events": len([item for item in model.busy if item.get("kind") == "event"]),
        "timetable_occurrences": len([item for item in model.busy if item.get("kind") in {"course", "timetable_exception"}]),
        "ics_events": len([item for item in model.busy if item.get("kind") == "ics"]),
        "virtual_instances": len([task for task in model.tasks if task.get("virtual")]),
        "pending_review": len(pending_ids),
        "outside_window": len(outside_ids),
        "excluded": excluded,
        "missing": missing,
        "overdue_items": overdue,
        "pending_review_items": pending,
        "outside_window_items": outside,
        "snoozed_items": snoozed,
        "protected_plans": protected,
        "recurrence": copy.deepcopy(model.recurrence_report),
        "timetable": copy.deepcopy(model.timetable_report),
        "ics": copy.deepcopy(model.ics_report),
        "split": copy.deepcopy(model.split_report),
        "other_gaps": [dict(item) for item in ((mapping or {}).get("other_gaps") or [])],
    }


def _m2_response(
    *,
    mode: str,
    revision: str,
    request_id: str | None,
    model: M2Model,
    evaluation: dict[str, Any],
    coverage: dict[str, Any],
    context_warnings: list[str],
    extra_repairs: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    candidate_comparison: dict[str, Any],
    stress: dict[str, Any] | None,
    started: float,
    scenario_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stop = evaluation.get("stop")
    baseline_core = copy.deepcopy(evaluation["baseline"])
    proposal_core = copy.deepcopy(evaluation["proposal"])
    for payload in (baseline_core, proposal_core):
        for key in ("id", "label", "description", "verification"):
            payload.pop(key, None)
    verification = {
        "ok": bool(
            verify_m2_result(model, baseline_core, stop=None)["ok"]
            and verify_m2_result(model, proposal_core, stop=stop)["ok"]
        ),
        "baseline": verify_m2_result(model, baseline_core, stop=None),
        "proposal": verify_m2_result(model, proposal_core, stop=stop),
        "candidates": [
            {"strategy": item["strategy"], **item["verification"]} for item in candidates
        ],
    }
    if not verification["ok"]:
        raise RuntimeError("M2 planner verification failed")
    outcome = _assess_outcome(model, evaluation, coverage)
    evaluation_for_explain = dict(evaluation)
    evaluation_for_explain["requested"] = outcome["requested"]
    explanation = build_explanation(
        model,
        evaluation_for_explain,
        extra_repairs=extra_repairs,
        context_warnings=context_warnings,
        coverage=coverage,
    )
    shortfall = _annotate_shortfall(
        explanation,
        status=outcome["status"],
        classification=outcome["classification"],
        has_stop=evaluation.get("stop") is not None,
        normalized=model.base,
        tasks=model.tasks,
    )
    all_repairs = list(evaluation.get("repairs") or []) + list(extra_repairs)
    result: dict[str, Any] = {
        "ok": True,
        "read_only": True,
        "mode": mode,
        "request_id": request_id,
        "input_revision": revision,
        "version": __version__,
        "planner_version": "m2",
        "now": tm.iso_text(model.now),
        "time_zone": tm.TIME_ZONE,
        "grid_minutes": model.grid,
        "buffer_minutes": model.buffer_minutes,
        "status": outcome["status"],
        "classification": outcome["classification"],
        "proof": outcome["proof"],
        "optimal": outcome["optimal"],
        "feasible": outcome["feasible"],
        "flags": outcome["flags"],
        "data_complete": outcome["data_complete"] and not bool(model.incomplete_reasons),
        "shortfall_minutes": (
            shortfall["minutes"]
            if shortfall is not None
            else (0 if outcome["status"] == "feasible" else None)
        ),
        "shortfall": shortfall,
        "coverage": coverage,
        "requested": outcome["requested"],
        "baseline": baseline_core,
        "proposal": proposal_core,
        "conflicts": evaluation.get("conflicts") or [],
        "repairs": all_repairs,
        "explanation": explanation,
        "tight_items": outcome["tight_items"],
        "is_tight": outcome["is_tight"],
        "tasks": _m2_task_summaries(model),
        "busy": _m2_busy_summaries(model),
        "available": _available_summaries(model.base),
        "verification": verification,
        "candidates": candidates,
        "candidate_comparison": candidate_comparison,
        "stress": stress,
        "m2": {
            "resources": [dict(value) for _, value in sorted(model.resources.items())],
            "resource_windows": [
                {
                    "resource_id": item["resource_id"],
                    "start": tm.iso_text(item["start"]),
                    "end": tm.iso_text(item["end"]),
                }
                for item in model.resource_windows
            ],
            "travel_times": [
                {"from": key[0], "to": key[1], "minutes": value}
                for key, value in sorted(model.travel.items())
            ],
            "travel_enabled": model.travel_enabled,
            "timetable": model.timetable_report,
            "ics": model.ics_report,
            "ics_included": model.ics_included,
            "recurrence": model.recurrence_report,
            "split": model.split_report,
            "fixed_conflicts": model.fixed_conflicts,
            "warnings": list(model.warnings),
            "incomplete_reasons": list(model.incomplete_reasons),
            "strategies": [dict(STRATEGY_META[key]) for key in ("earliest_finish", "deadline_buffer")],
        },
        "limits": {
            "strategy": "earliest_finish",
            "strategies": ["earliest_finish", "deadline_buffer"],
            "write_enabled": False,
            "apply_enabled": False,
            "undo_enabled": False,
            "timeout_ms": int(M2_PREVIEW_OPTIONS.time_limit_s * 1000),
            "max_nodes_per_solve": M2_PREVIEW_OPTIONS.max_nodes,
            "grid_minutes": GRID_MINUTES,
        },
        "timing_ms": int(round((_time.monotonic() - started) * 1000)),
    }
    if scenario_meta is not None:
        result["scenario"] = scenario_meta
    return result


def _base_response(
    *,
    mode: str,
    revision: str,
    request_id: str | None,
    normalized: NormalizedInput,
    evaluation: dict[str, Any],
    coverage: dict[str, Any],
    context_warnings: list[str],
    extra_repairs: list[dict[str, Any]],
    started: float,
    scenario_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stop = evaluation.get("stop")
    verification = _verify_all(normalized, evaluation, stop=stop)
    if not verification["ok"]:
        raise RuntimeError("planner verification failed: " + "; ".join(
            verification["baseline"]["errors"] + verification["proposal"]["errors"]
        ))
    outcome = _assess_outcome(normalized, evaluation, coverage)
    evaluation_for_explain = dict(evaluation)
    evaluation_for_explain["requested"] = outcome["requested"]
    explanation = build_explanation(
        normalized,
        evaluation_for_explain,
        extra_repairs=extra_repairs,
        context_warnings=context_warnings,
        coverage=coverage,
    )
    shortfall = _annotate_shortfall(
        explanation,
        status=outcome["status"],
        classification=outcome["classification"],
        has_stop=evaluation.get("stop") is not None,
        normalized=normalized,
        tasks=normalized.tasks,
    )
    all_repairs = list(evaluation.get("repairs") or []) + list(extra_repairs)
    result = {
        "ok": True,
        "read_only": True,
        "mode": mode,
        "request_id": request_id,
        "input_revision": revision,
        "version": __version__,
        "planner_version": "m1",
        "now": tm.iso_text(normalized.now),
        "time_zone": tm.TIME_ZONE,
        "grid_minutes": normalized.grid,
        "buffer_minutes": normalized.buffer_minutes,
        "status": outcome["status"],
        "classification": outcome["classification"],
        "proof": outcome["proof"],
        "optimal": outcome["optimal"],
        "feasible": outcome["feasible"],
        "flags": outcome["flags"],
        "data_complete": outcome["data_complete"],
        "shortfall_minutes": (
            shortfall["minutes"]
            if shortfall is not None
            else (0 if outcome["status"] == "feasible" else None)
        ),
        "shortfall": shortfall,
        "coverage": coverage,
        "requested": outcome["requested"],
        "baseline": evaluation["baseline"],
        "proposal": evaluation["proposal"],
        "conflicts": evaluation.get("conflicts") or [],
        "repairs": all_repairs,
        "explanation": explanation,
        "tight_items": outcome["tight_items"],
        "is_tight": outcome["is_tight"],
        "tasks": _task_summaries(normalized),
        "busy": _busy_summaries(normalized),
        "available": _available_summaries(normalized),
        "verification": verification,
        "limits": {
            "strategy": "earliest_finish",
            "write_enabled": False,
            "apply_enabled": False,
            "undo_enabled": False,
            "timeout_ms": int(PREVIEW_OPTIONS.time_limit_s * 1000),
            "max_nodes_per_solve": PREVIEW_OPTIONS.max_nodes,
            "grid_minutes": GRID_MINUTES,
        },
        "timing_ms": int(round((_time.monotonic() - started) * 1000)),
    }
    if scenario_meta is not None:
        result["scenario"] = scenario_meta
    return result


def _attach_m2_extras(
    response: dict[str, Any],
    raw: dict[str, Any],
    *,
    days: int,
    include_stress: bool,
) -> None:
    """Attach M2 candidates/stress to an M1-primary response (read-only)."""
    model, candidates, comparison = build_candidates(
        raw,
        expand_recurrences_flag=False,
        days=days,
        options=M2_PREVIEW_OPTIONS,
    )
    response["candidates"] = candidates
    response["candidate_comparison"] = comparison
    if include_stress:
        baseline = _m2_candidate_core(candidates[0])
        response["stress"] = stress_report(
            raw,
            model,
            baseline,
            days=days,
            options=M2_STRESS_OPTIONS,
        )
    response["m2"] = {
        **(response.get("m2") or {}),
        "resources": [dict(value) for _, value in sorted(model.resources.items())],
        "travel_enabled": model.travel_enabled,
        "timetable": model.timetable_report,
        "ics": model.ics_report,
        "ics_included": model.ics_included,
        "recurrence": model.recurrence_report,
        "split": model.split_report,
        "fixed_conflicts": model.fixed_conflicts,
        "warnings": list(model.warnings),
        "incomplete_reasons": list(model.incomplete_reasons),
        "strategies": [dict(STRATEGY_META[key]) for key in ("earliest_finish", "deadline_buffer")],
    }
    response["candidate_source"] = "m2_solver"


def _run_sample(
    payload: dict[str, Any],
    *,
    request_id: str | None,
    started: float,
) -> dict[str, Any]:
    data = load_acceptance()
    scenario_id = payload.get("scenario", "base")
    if not isinstance(scenario_id, str):
        raise _validation("scenario", "type", "scenario 必须是情景 ID")
    scenario = next((item for item in data["scenarios"] if item["id"] == scenario_id), None)
    if scenario is None:
        raise _validation("scenario", "unknown", f"未知样例情景：{scenario_id}")
    provided_revision = payload.get("input_revision")
    if provided_revision is not None and provided_revision != SAMPLE_REVISION:
        raise StaleRevisionError(SAMPLE_REVISION, provided_revision)
    default_day = tm.local_date(tm.parse_aware_iso(data["now"]))
    stop_request = _extract_stop(payload, default_day)
    scenario_raw = apply_scenario(data, scenario)
    normalized = normalize_input(scenario_raw)
    baseline = solve(normalized, options=PREVIEW_OPTIONS)
    if stop_request is not None:
        evaluation = evaluate_stop(
            normalized,
            stop_day=stop_request["date"],
            at=stop_request["at"],
            baseline=baseline,
            options=PREVIEW_OPTIONS,
            diagnostic_options=DIAGNOSTIC_OPTIONS,
            total_diagnostic_time_s=0.5,
        )
    else:
        evaluation = _baseline_only_evaluation(normalized, baseline)
    coverage = _coverage_for_sample(normalized)
    extra_repairs = _alternative_repairs(
        data,
        scenario_id,
        stop_request,
        evaluation["proposal"]["status"],
        options=PREVIEW_OPTIONS,
    )
    scenario_meta = {
        "id": scenario_id,
        "label": scenario.get("label", scenario_id),
        "date": default_day.isoformat(),
        "now": data["now"],
        "slider": SAMPLE_UI["slider"],
        "scenarios": [
            {"id": item["id"], "label": item.get("label", item["id"])}
            for item in data["scenarios"]
        ],
        "is_sample": True,
        "read_only": True,
        "note": "内置验收样例，全部为虚构数据；仅用于试走情景。",
    }
    response = _base_response(
        mode="sample",
        revision=SAMPLE_REVISION,
        request_id=request_id,
        normalized=normalized,
        evaluation=evaluation,
        coverage=coverage,
        context_warnings=["这是内置虚构验收样例，仅试算；不读取也不写入你的任务。"],
        extra_repairs=extra_repairs,
        started=started,
        scenario_meta=scenario_meta,
    )
    if payload.get("compare_candidates") or payload.get("stress"):
        _attach_m2_extras(
            response,
            scenario_raw,
            days=7,
            include_stress=bool(payload.get("stress")),
        )
    return response


def _run_real(
    store: Any,
    payload: dict[str, Any],
    *,
    request_id: str | None,
    started: float,
    now: datetime | None = None,
) -> dict[str, Any]:
    days_value = payload.get("days", 7)
    if isinstance(days_value, bool) or not isinstance(days_value, int) or not 1 <= days_value <= 7:
        raise _validation("days", "range", "days 必须是 1–7 的整数")
    durations = validate_durations(payload.get("durations"))
    availability_supplied = payload.get("availability") is not None
    availability = payload.get("availability") if availability_supplied else None
    if now is None:
        now_abs = int(datetime.now(tm.TZ).timestamp() // 60)
    else:
        now_abs = int(now.astimezone(tm.TZ).timestamp() // 60)
    mapping = map_store(
        store,
        now=now_abs,
        days=days_value,
        availability=availability,
        durations=durations,
    )
    revision = mapping["revision"]
    provided_revision = payload.get("input_revision")
    if provided_revision is not None and provided_revision != revision:
        raise StaleRevisionError(revision, provided_revision)
    default_day = tm.local_date(now_abs)
    stop_request = _extract_stop(payload, default_day)
    raw = mapping["raw"]
    task_rules = _task_rules_from_payload(payload)
    _apply_task_rules(raw, mapping, task_rules)
    for key in M2_TOP_KEYS:
        if key in payload:
            raw[key] = copy.deepcopy(payload[key])
    # A saved work segment already occupies time. Do not reapply its draft lock.
    if getattr(store,"release",None):
        for task in raw["tasks"]:
            if task["id"]==store.release[0]:
                task["release_at"]=store.release[1]
    fixed = {p["task_id"]: max((tm.parse_aware_iso(s["at"]) + s["minutes"] for s in p["plan"]["segments"]
                                 if not s.get("result")),default=now_abs)
             for p in mapping["protected_plans"] if p["reason"] == "adopted"}
    if fixed:
        if isinstance(raw.get("locked_blocks"), list):
            raw["locked_blocks"] = [b for b in raw["locked_blocks"]
                                    if not isinstance(b, dict) or str(b.get("task_id")) not in fixed]
        for task in raw["tasks"]:
            deps = task.get("depends_on")
            if isinstance(deps, list) and all(isinstance(d, str) for d in deps):
                ends = [fixed[d] for d in deps if d in fixed]
                if ends:
                    previous = tm.parse_aware_iso(task["release_at"]) if task.get("release_at") else now_abs
                    task["release_at"] = tm.iso_text(max(previous, *ends))
                    task["depends_on"] = [d for d in deps if d not in fixed]
    if raw.get("ics_text") not in (None, ""):
        raw["ics_include"] = bool(payload.get("ics_include", False))
    else:
        raw["ics_include"] = False
    if payload.get("travel_enabled") is not None:
        raw["travel_enabled"] = bool(payload.get("travel_enabled"))
    compare_candidates = bool(payload.get("compare_candidates"))
    include_stress = bool(payload.get("stress"))

    if has_m2_features(raw):
        model, candidates, comparison = build_candidates(
            raw,
            expand_recurrences_flag=False,
            days=days_value,
            options=M2_PREVIEW_OPTIONS,
        )
        earliest_core = _m2_candidate_core(candidates[0])
        if stop_request is not None:
            evaluation = evaluate_m2_stop(
                model,
                stop_day=stop_request["date"],
                at=stop_request["at"],
                baseline=earliest_core,
                options=M2_PREVIEW_OPTIONS,
            )
        else:
            evaluation = m2_baseline_only_evaluation(model, earliest_core)
        coverage = _m2_coverage(model, mapping)
        warnings = _context_warnings_real(
            coverage,
            mapping,
            availability_was_supplied=availability_supplied,
        )
        for text in model.warnings:
            if text not in warnings:
                warnings.append(text)
        stress = (
            stress_report(
                raw,
                model,
                earliest_core,
                days=days_value,
                options=M2_STRESS_OPTIONS,
            )
            if include_stress
            else None
        )
        response = _m2_response(
            mode="real",
            revision=revision,
            request_id=request_id,
            model=model,
            evaluation=evaluation,
            coverage=coverage,
            context_warnings=warnings,
            extra_repairs=[],
            candidates=candidates,
            candidate_comparison=comparison,
            stress=stress,
            started=started,
        )

        return _add_today(response, model, mapping, stop_request)

    normalized = normalize_input(raw)
    baseline = solve(normalized, options=PREVIEW_OPTIONS)
    if stop_request is not None:
        evaluation = evaluate_stop(
            normalized,
            stop_day=stop_request["date"],
            at=stop_request["at"],
            baseline=baseline,
            options=PREVIEW_OPTIONS,
            diagnostic_options=DIAGNOSTIC_OPTIONS,
            total_diagnostic_time_s=0.5,
        )
    else:
        evaluation = _baseline_only_evaluation(normalized, baseline)
    coverage = _coverage_for_real(normalized, mapping)
    warnings = _context_warnings_real(
        coverage,
        mapping,
        availability_was_supplied=availability_supplied,
    )
    response = _base_response(
        mode="real",
        revision=revision,
        request_id=request_id,
        normalized=normalized,
        evaluation=evaluation,
        coverage=coverage,
        context_warnings=warnings,
        extra_repairs=[],
        started=started,
    )
    if compare_candidates or include_stress:
        _attach_m2_extras(
            response,
            raw,
            days=days_value,
            include_stress=include_stress,
        )
    model = build_m2_model(raw, expand_recurrences_flag=False, days=days_value)
    return _add_today(response, model, mapping, stop_request)


def _add_today(response, model, mapping, stop_request):
    from .tonight import verdict, week_risks
    response["today"] = verdict(model, mapping, stop_request, M2_PREVIEW_OPTIONS)
    response["week_risks"] = week_risks(model, response, _free_minutes)
    return response


def preview_for_store(
    store: Any,
    payload: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only preview.  This function performs zero Store writes."""
    started = _time.monotonic()
    if not isinstance(payload, dict):
        raise _validation("$", "type", "请求体必须是 JSON 对象")
    request_id = _request_id(payload)
    mode = payload.get("mode", "real")
    if mode not in {"real", "sample"}:
        raise _validation("mode", "enum", "mode 只能是 real 或 sample")
    strategy = payload.get("strategy", "earliest_finish")
    if strategy != "earliest_finish":
        raise _validation("strategy", "enum", "M1 只支持 earliest_finish")
    if mode == "sample":
        return _run_sample(payload, request_id=request_id, started=started)
    return _run_real(store, payload, request_id=request_id, started=started, now=now)


def context_for_store(
    store: Any,
    *,
    days: int = 7,
    now: int | None = None,
) -> dict[str, Any]:
    return build_context(store, now=now, days=days)


def context_raw_for_tests(
    store: Any, *, now: int, days: int = 7, durations: dict[str, int] | None = None
) -> dict[str, Any]:
    """Small test helper returning the mapped raw input and report."""
    return map_store(store, now=now, days=days, durations=durations or {})
