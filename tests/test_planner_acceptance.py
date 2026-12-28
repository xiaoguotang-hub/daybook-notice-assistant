from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from notice_app.planner.acceptance import (
    FIXTURE_PATH,
    SLIDER_END_CLOCK,
    SLIDER_START_CLOCK,
    SLIDER_STEP_MINUTES,
    load_acceptance,
    run_acceptance,
)
from notice_app.planner.explain import build_conflicts, evaluate_stop
from notice_app.planner.input import apply_scenario, normalize_input
from notice_app.planner.solver import solve
from notice_app.planner.verify import verify_result
from notice_app.planner import timeutil as tm

class TestAcceptanceSample(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = load_acceptance()
        cls.report = run_acceptance()

    def test_three_scenarios_match_expected_earliest_and_optimum_is_proved(self):
        self.assertTrue(self.report["ok"], self.report["errors"])
        expected = {"base": "20:15", "earlier": "21:15", "extra": "19:15"}
        for scenario in self.data["scenarios"]:
            out = self.report["scenarios"][scenario["id"]]
            self.assertEqual(out["earliest"], scenario["expected_earliest"])
            self.assertEqual(out["earliest"], expected[scenario["id"]])
            self.assertEqual(out["status"], "feasible")
            self.assertEqual(out["proof"], "exhaustive_grid")
            self.assertTrue(out["optimal"])
            self.assertTrue(out["verified"])

    def test_standard_solution_and_zero_buffer_are_derived(self):
        # Input-derived result, not a lookup table in the solver.
        base = normalize_input(self.data)
        raw_copy = copy.deepcopy(self.data)
        result = solve(base)
        self.assertTrue(verify_result(base, result)["ok"])
        self.assertEqual(result["finish_local"], "20:15")
        by_slot = {(b["task_id"], b["segment"]): b for b in result["blocks"]}
        self.assertEqual(by_slot[("A", 1)]["start"][11:16], "19:00")
        self.assertEqual(by_slot[("B", 1)]["start"][11:16], "19:15")
        self.assertEqual(by_slot[("C", 1)]["start"][11:16], "14:00")
        self.assertEqual(by_slot[("B", 2)]["start"][11:16], "19:00")
        # Zero submission buffer: B's second chunk ends exactly at its deadline.
        self.assertEqual(by_slot[("B", 2)]["end"][11:16], "20:00")
        self.assertEqual(self.data, raw_copy, "solver must never mutate its input")

    def test_six_checks_match_expected_feasible_and_extension(self):
        self.assertEqual(len(self.report["checks"]), 6)
        self.assertEqual(len(self.data["checks"]), 6)
        for expected, actual in zip(self.data["checks"], self.report["checks"]):
            self.assertEqual(actual["scenario"], expected["scenario"])
            self.assertEqual(actual["stop"], expected["stop"])
            self.assertEqual(actual["actual_feasible"], expected["feasible"])
            self.assertEqual(actual["actual_extend_minutes"], expected["extend_minutes"])
            self.assertTrue(actual["ok"])
            self.assertTrue(actual["verified"], actual["conflict"])
        # The two boundary checks are adjacent 15-minute slider positions.
        by_key = {(c["scenario"], c["stop"]): c for c in self.report["checks"]}
        self.assertFalse(by_key[("base", "20:00")]["actual_feasible"])
        self.assertTrue(by_key[("base", "20:15")]["actual_feasible"])
        self.assertEqual(by_key[("base", "20:00")]["actual_extend_minutes"], 15)

    def test_all_45_slider_positions_monotone_and_exact(self):
        sliders = self.report["sliders"]
        self.assertEqual(sliders["total"], 45)
        self.assertEqual(sliders["expected_total"], 45)
        self.assertEqual(len(sliders["rows"]), 45)
        self.assertEqual(
            len(sliders["rows"]),
            3
            * ((SLIDER_END_CLOCK - SLIDER_START_CLOCK) // SLIDER_STEP_MINUTES + 1),
        )
        by_scenario: dict[str, list[dict]] = {}
        for row in sliders["rows"]:
            by_scenario.setdefault(row["scenario"], []).append(row)
            self.assertEqual(row["feasible"], row["expected_feasible"])
            self.assertEqual(row["extend_minutes"], row["expected_extend_minutes"])
            self.assertEqual(row["status"], "feasible" if row["feasible"] else "infeasible")
            self.assertEqual(row["proof"], "exhaustive_grid")
        for scenario_id, rows in by_scenario.items():
            self.assertEqual(len(rows), 15)
            self.assertTrue(sliders["by_scenario"][scenario_id]["monotone"])
            flags = [row["feasible"] for row in rows]
            first_true = flags.index(True)
            self.assertTrue(all(flags[first_true:]))
            self.assertFalse(any(flags[:first_true]))
            self.assertEqual(rows[first_true]["stop"], rows[first_true]["earliest"])
            for row in rows:
                expected_ext = max(0, self._clock(row["earliest"]) - self._clock(row["stop"]))
                self.assertEqual(row["extend_minutes"], expected_ext)
                # A stop at/after earliest always finishes at or before the stop.
                if row["feasible"]:
                    self.assertLessEqual(self._clock(row["earliest"]), self._clock(row["stop"]))

    @staticmethod
    def _clock(hhmm: str) -> int:
        hh, mm = hhmm.split(":")
        return int(hh) * 60 + int(mm)

    def test_conflict_witness_for_eight_oclock_is_data_derived(self):
        base = normalize_input(self.data)
        stop = tm.local_minute(tm.local_date(base.now), 20 * 60)
        conflicts = build_conflicts(
            base,
            stop={"start": stop, "end": tm.next_midnight(stop)},
        )
        self.assertTrue(conflicts)
        primary = conflicts[0]
        self.assertEqual(primary["kind"], "contiguous_window")
        self.assertEqual(primary["task_id"], "B")
        self.assertEqual(primary["required"], 60)
        self.assertEqual(primary["best_free"], 45)
        self.assertEqual(primary["blocking_task_ids"], ["A", "C"])
        self.assertEqual(primary["unplaced_work_minutes"], 60)

    def test_earlier_deadline_witness_and_extra_scenario_extension(self):
        earlier_raw = apply_scenario(self.data, self.data["scenarios"][1])
        earlier = normalize_input(earlier_raw)
        evaluation = evaluate_stop(
            earlier, stop_day="2026-12-28", at="20:15"
        )
        conflict = evaluation["conflicts"][0]
        self.assertEqual(conflict["task_id"], "B")
        self.assertEqual(conflict["required"], 60)
        self.assertEqual(conflict["best_free"], 30)
        self.assertEqual(conflict["blocking_task_ids"], ["C"])
        self.assertEqual(evaluation["requested"]["extend_minutes"], 60)

        extra_raw = apply_scenario(self.data, self.data["scenarios"][2])
        extra = normalize_input(extra_raw)
        ev = evaluate_stop(extra, stop_day="2026-12-28", at="19:00")
        self.assertEqual(ev["conflicts"][0]["task_id"], "A")
        self.assertEqual(ev["conflicts"][0]["required"], 15)
        self.assertEqual(ev["conflicts"][0]["best_free"], 0)
        self.assertEqual(ev["requested"]["extend_minutes"], 15)

    def test_scenario_patch_never_mutates_original_tasks(self):
        before = copy.deepcopy(self.data)
        scenario = self.data["scenarios"][1]
        patched = apply_scenario(self.data, scenario)
        solve(normalize_input(patched))
        self.assertEqual(self.data, before)
        self.assertEqual(self.data["tasks"][1]["deadline"], "2026-12-29T20:00:00+08:00")
        self.assertEqual(patched["tasks"][1]["deadline"], "2026-12-29T19:30:00+08:00")
        self.assertEqual(patched["tasks"][0], self.data["tasks"][0])
        self.assertEqual(patched["tasks"][2], self.data["tasks"][2])


if __name__ == "__main__":
    unittest.main()
