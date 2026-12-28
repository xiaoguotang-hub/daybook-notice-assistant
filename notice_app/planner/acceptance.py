"""Acceptance runner for the bundled 02 sample.

No expected finish value participates in solving.  Expectations are compared
only after the solver and independent verifier have produced a result.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from .explain import build_explanation, evaluate_stop
from .input import apply_scenario, normalize_input
from .solver import solve
from .verify import verify_result
from . import timeutil as tm

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "acceptance-v1.json"
SLIDER_START_CLOCK = 19 * 60
SLIDER_END_CLOCK = 22 * 60 + 30
SLIDER_STEP_MINUTES = 15


def load_acceptance() -> dict[str, Any]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def run_acceptance(data: dict[str, Any] | None = None) -> dict[str, Any]:
    data = copy.deepcopy(data or load_acceptance())
    errors: list[str] = []
    scenarios_out: dict[str, dict[str, Any]] = {}
    scenario_by_id = {item["id"]: item for item in data["scenarios"]}
    normalized_by_id = {}
    baseline_by_id = {}

    for scenario in data["scenarios"]:
        scenario_id = scenario["id"]
        normalized = normalize_input(apply_scenario(data, scenario))
        baseline = solve(normalized)
        verdict = verify_result(normalized, baseline)
        normalized_by_id[scenario_id] = normalized
        baseline_by_id[scenario_id] = baseline
        computed = baseline.get("finish_local")
        expected = scenario.get("expected_earliest")
        if computed != expected:
            errors.append(
                f"情景 {scenario_id} 最早收工应为 {expected}，实际 {computed}"
            )
        if baseline["status"] != "feasible":
            errors.append(f"情景 {scenario_id} 未得到可行解：{baseline['status']}")
        if not verdict["ok"]:
            errors.extend(f"{scenario_id} 校验失败：{item}" for item in verdict["errors"])
        scenarios_out[scenario_id] = {
            "id": scenario_id,
            "label": scenario.get("label", scenario_id),
            "status": baseline["status"],
            "proof": baseline["proof"],
            "optimal": baseline["optimal"],
            "earliest": computed,
            "finish": baseline.get("finish"),
            "verified": verdict["ok"],
            "blocks": [
                {
                    "block_id": block["block_id"],
                    "task_id": block["task_id"],
                    "start": block["start"],
                    "end": block["end"],
                    "real_minutes": block["real_minutes"],
                    "reserved_minutes": block["reserved_minutes"],
                }
                for block in baseline.get("blocks", [])
            ],
            "stats": baseline.get("stats", {}),
        }

    checks_out: list[dict[str, Any]] = []
    for check in data.get("checks", []):
        scenario_id = check["scenario"]
        if scenario_id not in normalized_by_id:
            errors.append(f"checks 引用了未知情景：{scenario_id}")
            continue
        normalized = normalized_by_id[scenario_id]
        stop_day = copy.deepcopy(data["now"])[:10]
        evaluation = evaluate_stop(
            normalized,
            stop_day=stop_day,
            at=check["stop"],
            baseline=baseline_by_id[scenario_id],
        )
        actual_feasible = evaluation["requested"]["feasible"]
        actual_extend = evaluation["requested"]["extend_minutes"]
        # Verify the constrained feasible proposal itself, not only the baseline.
        verified = True
        if evaluation["proposal"]["status"] == "feasible":
            verdict = verify_result(normalized, evaluation["proposal"], stop=evaluation["stop"])
            verified = verdict["ok"]
            if not verified:
                errors.extend(
                    f"check {scenario_id}@{check['stop']} 校验失败：{item}"
                    for item in verdict["errors"]
                )
        ok = (
            actual_feasible == check["feasible"]
            and actual_extend == check["extend_minutes"]
            and verified
        )
        if actual_feasible != check["feasible"]:
            errors.append(
                f"check {scenario_id}@{check['stop']} feasible 应为 {check['feasible']}，实际 {actual_feasible}"
            )
        if actual_extend != check["extend_minutes"]:
            errors.append(
                f"check {scenario_id}@{check['stop']} extend_minutes 应为 {check['extend_minutes']}，实际 {actual_extend}"
            )
        checks_out.append(
            {
                "scenario": scenario_id,
                "stop": check["stop"],
                "expected_feasible": check["feasible"],
                "actual_feasible": actual_feasible,
                "expected_extend_minutes": check["extend_minutes"],
                "actual_extend_minutes": actual_extend,
                "verified": verified,
                "ok": ok,
                "conflict": (
                    evaluation["conflicts"][0]
                    if evaluation["conflicts"]
                    else None
                ),
                "repairs": evaluation["repairs"],
                "explanation": build_explanation(normalized, evaluation),
            }
        )

    # All slider positions (19:00..22:30, 15-minute step) for each scenario.
    slider_rows: list[dict[str, Any]] = []
    by_scenario: dict[str, dict[str, Any]] = {}
    for scenario in data["scenarios"]:
        scenario_id = scenario["id"]
        normalized = normalized_by_id[scenario_id]
        baseline = baseline_by_id[scenario_id]
        earliest = baseline["finish_minutes"]
        stop_day = copy.deepcopy(data["now"])[:10]
        flags: list[bool | None] = []
        for clock in range(
            SLIDER_START_CLOCK, SLIDER_END_CLOCK + 1, SLIDER_STEP_MINUTES
        ):
            at = tm.clock_text(clock)
            evaluation = evaluate_stop(
                normalized,
                stop_day=stop_day,
                at=at,
                baseline=baseline,
            )
            feasible = evaluation["requested"]["feasible"]
            extend = evaluation["requested"]["extend_minutes"]
            stop_abs = tm.local_minute(tm.local_date(normalized.now), clock)
            expected_feasible = clock >= (earliest - tm.local_day_start(tm.local_date(normalized.now)))
            expected_extend = max(0, int(earliest - stop_abs)) if expected_feasible else max(0, int(earliest - stop_abs))
            # For every grid stop the earliest proven finish gives the exact
            # monotone threshold and the shortest extension.
            if feasible != expected_feasible:
                errors.append(
                    f"滑块 {scenario_id}@{at} feasible 应为 {expected_feasible}，实际 {feasible}"
                )
            if feasible and extend != 0:
                errors.append(f"滑块 {scenario_id}@{at} 已可行但 extend_minutes={extend}")
            if not feasible and extend != max(0, int(earliest - stop_abs)):
                errors.append(
                    f"滑块 {scenario_id}@{at} extend_minutes 应为 {max(0, int(earliest - stop_abs))}，实际 {extend}"
                )
            flags.append(feasible)
            slider_rows.append(
                {
                    "scenario": scenario_id,
                    "stop": at,
                    "feasible": feasible,
                    "extend_minutes": extend,
                    "earliest": baseline.get("finish_local"),
                    "expected_feasible": expected_feasible,
                    "expected_extend_minutes": expected_extend,
                    "status": evaluation["requested"]["status"],
                    "proof": evaluation["requested"]["proof"],
                }
            )
        # Monotonicity: once a finish time becomes feasible, every later slider
        # position must remain feasible.
        first_true = next((i for i, value in enumerate(flags) if value is True), None)
        monotone = first_true is not None and all(flags[first_true:]) and not any(flags[:first_true])
        if not monotone:
            errors.append(f"滑块 {scenario_id} 可行性不满足单调性：{flags}")
        by_scenario[scenario_id] = {
            "positions": len(flags),
            "monotone": monotone,
            "first_feasible": (
                tm.clock_text(SLIDER_START_CLOCK + first_true * SLIDER_STEP_MINUTES)
                if first_true is not None
                else None
            ),
            "earliest": baseline.get("finish_local"),
        }

    return {
        "ok": not errors,
        "errors": errors,
        "now": data["now"],
        "grid_minutes": data["grid_minutes"],
        "scenarios": scenarios_out,
        "checks": checks_out,
        "sliders": {
            "total": len(slider_rows),
            "expected_total": len(data["scenarios"])
            * ((SLIDER_END_CLOCK - SLIDER_START_CLOCK) // SLIDER_STEP_MINUTES + 1),
            "range": ["19:00", "22:30"],
            "step_minutes": SLIDER_STEP_MINUTES,
            "by_scenario": by_scenario,
            "rows": slider_rows,
        },
    }


if __name__ == "__main__":
    report = run_acceptance()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["ok"] else 1)
