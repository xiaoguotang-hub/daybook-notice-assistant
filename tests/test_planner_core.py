from __future__ import annotations

import copy
import json
import random
import unittest
from datetime import date, datetime, time, timedelta, timezone

from notice_app.planner.acceptance import load_acceptance
from notice_app.planner.explain import (
    build_conflicts,
    build_explanation,
    evaluate_stop,
    tight_items,
)
from notice_app.planner.input import (
    ValidationError,
    apply_scenario,
    normalize_input,
)
from notice_app.planner.solver import SolveOptions, solve
from notice_app.planner.verify import (
    VerificationError,
    assert_valid_schedule,
    verify_result,
    verify_schedule,
)
from notice_app.planner import timeutil as tm

TZ = timezone(timedelta(hours=8))


def _iso(day: str, clock: str) -> str:
    return f"{day}T{clock}:00+08:00"


def _shift_iso(text: str, minutes: int) -> str:
    return (
        datetime.fromisoformat(text) + timedelta(minutes=minutes)
    ).isoformat(timespec="seconds")


class PlannerCase(unittest.TestCase):
    def make_raw(self, **overrides):
        raw = {
            "version": 1,
            "locale": "zh-CN",
            "time_zone": "Asia/Shanghai",
            "now": "2026-12-28T18:45:00+08:00",
            "grid_minutes": 15,
            "buffer_minutes": 0,
            "break_minutes": 0,
            "available": [],
            "tasks": [],
        }
        raw.update(overrides)
        return raw

    def task(
        self,
        task_id: str,
        deadline: str,
        *,
        chunk: int = 15,
        count: int = 1,
        release_at: str | None = None,
        title: str | None = None,
        **extra,
    ):
        item = {
            "id": task_id,
            "title": title or f"事项 {task_id}",
            "deadline": deadline,
            "chunk_minutes": chunk,
            "chunk_count": count,
            "release_at": release_at,
        }
        item.update(extra)
        return item


class TestCoreConstraints(PlannerCase):
    def test_buffer_15_moves_report_both_tonight_without_moving_fixed_lab(self):
        raw = copy.deepcopy(load_acceptance())
        raw["buffer_minutes"] = 15
        normalized = normalize_input(raw)
        result = solve(normalized)
        self.assertTrue(verify_result(normalized, result)["ok"])
        self.assertEqual(result["status"], "feasible")
        self.assertEqual(result["finish_local"], "21:15")
        tasks = {task["id"]: task for task in normalized.tasks}
        self.assertEqual(tasks["A"]["effective_deadline"], tasks["A"]["deadline"] - 15)
        self.assertEqual(tasks["B"]["effective_deadline"], tasks["B"]["deadline"] - 15)
        # The reserved lab is an exact one-chunk window, not a submission with
        # a buffer.  It keeps official/effective 15:00 and stays 14:00-15:00.
        self.assertEqual(tasks["C"]["buffer_applied"], 0)
        self.assertEqual(tasks["C"]["effective_deadline"], tasks["C"]["deadline"])
        c_block = next(block for block in result["blocks"] if block["task_id"] == "C")
        self.assertEqual(c_block["start"][11:16], "14:00")
        self.assertEqual(c_block["end"][11:16], "15:00")
        # With a real 15-minute buffer, B no longer ends exactly on the limit.
        self.assertEqual(tight_items(normalized, result), [])
        self.assertIn("21:15", build_explanation(
            normalized,
            evaluate_stop(normalized, stop_day="2026-12-28", at="20:00", baseline=result),
        )["reason"])

    def test_zero_buffer_is_explicitly_tight_not_infeasible(self):
        normalized = normalize_input(load_acceptance())
        result = solve(normalized)
        tight = tight_items(normalized, result)
        self.assertEqual([item["task_id"] for item in tight], ["B"])
        self.assertEqual(tight[0]["margin_minutes"], 0)
        evaluation = evaluate_stop(normalized, stop_day="2026-12-28", at="20:15")
        explanation = build_explanation(normalized, evaluation)
        self.assertEqual(evaluation["proposal"]["status"], "feasible")
        self.assertEqual(explanation["tone"], "warn")
        self.assertIn("没有提交余量", explanation["reason"])
        self.assertIn("排得下", explanation["headline"])

    def test_thirty_plus_thirty_cannot_hold_one_sixty_minute_chunk(self):
        raw = self.make_raw(
            now="2026-12-28T18:00:00+08:00",
            available=[
                ["2026-12-28", "19:00", "19:30"],
                ["2026-12-28", "20:00", "20:30"],
            ],
            tasks=[self.task("L", "2026-12-28T22:00:00+08:00", chunk=60)],
        )
        normalized = normalize_input(raw)
        result = solve(normalized)
        self.assertEqual(result["status"], "infeasible")
        self.assertEqual(result["proof"], "exhaustive_grid")
        self.assertEqual(result["blocks"], [])
        conflict = build_conflicts(normalized)[0]
        self.assertEqual(conflict["required"], 60)
        self.assertEqual(conflict["best_free"], 30)
        self.assertEqual(conflict["unplaced_work_minutes"], 60)
        self.assertTrue(verify_result(normalized, result)["ok"])

    def test_greedy_short_first_fails_and_solver_backtracks(self):
        # Availability cells 19:15..20:45.  Short S's earliest legal slot is
        # 20:00-20:15; putting it there splits the only 105-minute window into
        # 45 + 45 minutes, so the 60-minute L cannot fit.  The solver must
        # backtrack to S at 20:15-20:30 and L at 19:15-20:15.
        raw = self.make_raw(
            now="2026-12-28T19:00:00+08:00",
            available=[["2026-12-28", "19:15", "21:00"]],
            tasks=[
                self.task(
                    "S", "2026-12-28T20:45:00+08:00", chunk=15, release_at="2026-12-28T20:00:00+08:00", title="短任务"
                ),
                self.task("L", "2026-12-28T21:00:00+08:00", chunk=60, title="长任务"),
            ],
        )
        normalized = normalize_input(raw)
        result = solve(normalized)
        self.assertTrue(verify_result(normalized, result)["ok"])
        self.assertEqual(result["status"], "feasible")
        self.assertEqual(result["finish_local"], "20:30")
        starts = {block["task_id"]: block["start"][11:16] for block in result["blocks"]}
        self.assertEqual(starts, {"L": "19:15", "S": "20:15"})
        self.assertGreaterEqual(result["stats"]["backtracks"], 1)

        # Explicit naive greedy: earliest legal slot for the earlier deadline
        # task, no backtracking.
        short = next(t for t in normalized.tasks if t["id"] == "S")
        long_task = next(t for t in normalized.tasks if t["id"] == "L")
        short_earliest_start = tm.ceil_grid(short["release_at"], normalized.grid)
        short_earliest_end = short_earliest_start + short["chunk_minutes"]
        short_start_clock = short_earliest_start - tm.local_day_start(tm.local_date(short_earliest_start))
        short_end_clock = short_earliest_end - tm.local_day_start(tm.local_date(short_earliest_end))
        remaining = [
            start
            for start in range(19 * 60 + 15, 21 * 60 - 60 + 1, 15)
            if start + 60 <= short_start_clock or start >= short_end_clock
        ]
        # No 60-minute contiguous legal start remains inside 19:15-21:00
        # after greedily taking the earliest short slot 20:00-20:15.
        self.assertEqual(remaining, [])
        self.assertLess(short["deadline"], long_task["deadline"])

    def test_locked_meeting_and_required_class_report_both_parties(self):
        raw = self.make_raw(
            available=[["2026-12-28", "19:00", "22:30"]],
            tasks=[self.task("A", "2026-12-28T22:00:00+08:00", chunk=15)],
            busy=[
                {
                    "id": "meeting",
                    "title": "锁定会议",
                    "start": "2026-12-28T19:30:00+08:00",
                    "end": "2026-12-28T20:30:00+08:00",
                },
                {
                    "id": "class",
                    "title": "必修课",
                    "start": "2026-12-28T20:00:00+08:00",
                    "end": "2026-12-28T21:00:00+08:00",
                },
            ],
        )
        normalized = normalize_input(raw)
        result = solve(normalized)
        self.assertEqual(result["status"], "infeasible")
        self.assertEqual(result["proof"], "fixed_conflict")
        self.assertEqual(len(result["locked_conflicts"]), 1)
        conflict = result["locked_conflicts"][0]
        self.assertEqual({conflict["a_id"], conflict["b_id"]}, {"meeting", "class"})
        self.assertEqual(conflict["overlap_minutes"], 30)
        self.assertIn("锁定会议", conflict["message"])
        self.assertIn("必修课", conflict["message"])
        self.assertIn(conflict["overlap_start"][11:16], {"20:00"})
        self.assertEqual(conflict["overlap_end"][11:16], "20:30")
        self.assertTrue(verify_result(normalized, result)["ok"])
        evaluation = evaluate_stop(normalized, stop_day="2026-12-28", at="22:00")
        explanation = build_explanation(normalized, evaluation)
        self.assertIn("固定安排相撞", explanation["headline"])
        self.assertIn("锁定会议", explanation["reason"])
        self.assertIn("必修课", explanation["reason"])

    def test_fixed_work_block_against_busy_is_a_locked_overlap(self):
        raw = self.make_raw(
            available=[["2026-12-28", "19:00", "22:30"]],
            tasks=[
                self.task(
                    "PLAN",
                    "2026-12-28T21:00:00+08:00",
                    chunk=60,
                    fixed_start="2026-12-28T19:00:00+08:00",
                    fixed_end="2026-12-28T20:00:00+08:00",
                )
            ],
            busy=[{
                "id": "lab",
                "title": "已预约机房",
                "start": "2026-12-28T19:30:00+08:00",
                "end": "2026-12-28T20:00:00+08:00",
            }],
        )
        normalized = normalize_input(raw)
        result = solve(normalized)
        self.assertEqual(result["status"], "infeasible")
        evaluation = evaluate_stop(normalized, stop_day="2026-12-28", at="22:00")
        conflict = evaluation["conflicts"][0]
        self.assertEqual(conflict["kind"], "locked_overlap")
        self.assertEqual(conflict["a_id"], "PLAN")
        self.assertEqual(conflict["b_id"], "lab")
        self.assertEqual(conflict["overlap_minutes"], 30)

    def test_feasible_work_does_not_pretend_the_evening_is_fully_free(self):
        raw = self.make_raw(
            available=[["2026-12-28", "19:00", "22:30"]],
            tasks=[self.task("A", "2026-12-28T20:00:00+08:00", chunk=15)],
            busy=[{
                "id": "meeting",
                "title": "班会",
                "start": "2026-12-28T20:30:00+08:00",
                "end": "2026-12-28T21:00:00+08:00",
            }],
        )
        normalized = normalize_input(raw)
        evaluation = evaluate_stop(normalized, stop_day="2026-12-28", at="20:00")
        self.assertEqual(evaluation["proposal"]["status"], "feasible")
        self.assertFalse(evaluation["requested"]["fully_free"])
        self.assertEqual(evaluation["requested"]["fixed_after_stop"][0]["id"], "meeting")
        explanation = build_explanation(normalized, evaluation)
        self.assertIn("不能完全自由", explanation["reason"])
        self.assertIn("班会", explanation["reason"])
        self.assertEqual(explanation["tone"], "warn")


class TestCriticalTimes(PlannerCase):
    def test_now_1937_skips_past_starts_and_keeps_official_2007_deadline(self):
        raw = self.make_raw(
            now="2026-12-28T19:37:00+08:00",
            available=[["2026-12-28", "19:00", "21:00"]],
            tasks=[self.task("A", "2026-12-28T20:07:00+08:00", chunk=15)],
        )
        normalized = normalize_input(raw)
        result = solve(normalized)
        self.assertTrue(verify_result(normalized, result)["ok"])
        block = result["blocks"][0]
        self.assertEqual(block["start"][11:16], "19:45")
        self.assertEqual(block["end"][11:16], "20:00")
        # Rounded grid bound must not overwrite the official non-grid time.
        self.assertEqual(normalized.tasks[0]["deadline_iso"], "2026-12-28T20:07:00+08:00")
        self.assertEqual(block["end"][11:16:], "20:00")
        self.assertLessEqual(block["end_minute"], normalized.tasks[0]["effective_deadline"])

    def test_off_grid_deadline_is_floored_for_grid_start_not_rewritten(self):
        raw = self.make_raw(
            now="2026-12-28T18:00:00+08:00",
            available=[["2026-12-28", "19:00", "21:00"]],
            tasks=[self.task("A", "2026-12-28T20:07:00+08:00", chunk=15)],
            busy=[{
                "id": "occupies-until-1945",
                "title": "已占用",
                "start": "2026-12-28T19:00:00+08:00",
                "end": "2026-12-28T19:45:00+08:00",
            }],
        )
        normalized = normalize_input(raw)
        result = solve(normalized)
        self.assertEqual(result["status"], "feasible")
        block = result["blocks"][0]
        self.assertEqual((block["start"][11:16], block["end"][11:16]), ("19:45", "20:00"))
        self.assertEqual(normalized.tasks[0]["deadline_iso"], "2026-12-28T20:07:00+08:00")
        self.assertEqual(normalized.tasks[0]["effective_deadline_iso"], "2026-12-28T20:07:00+08:00")
        self.assertTrue(verify_result(normalized, result)["ok"])

    def test_non_grid_release_and_non_grid_window_bounds_round_in_the_safe_direction(self):
        raw = self.make_raw(
            now="2026-12-28T18:00:00+08:00",
            available=[["2026-12-28", "19:10", "20:30"]],
            tasks=[self.task("A", "2026-12-28T21:00:00+08:00", chunk=45, release_at="2026-12-28T19:37:00+08:00")],
        )
        normalized = normalize_input(raw)
        result = solve(normalized)
        self.assertTrue(verify_result(normalized, result)["ok"])
        block = result["blocks"][0]
        self.assertEqual((block["start"][11:16], block["end"][11:16]), ("19:45", "20:30"))
        # Start is rounded up from release 19:37 to 19:45; the 45-minute
        # chunk then uses the grid up to the 20:30 window end.
        self.assertEqual(block["grid_end"][11:16], "20:30")
        self.assertLessEqual(tm.parse_aware_iso(block["grid_end"]), tm.parse_aware_iso("2026-12-28T20:30:00+08:00"))

    def test_window_only_off_grid_end_blocks_partial_overhang_cell(self):
        raw = self.make_raw(
            now="2026-12-28T18:00:00+08:00",
            available=[["2026-12-28", "19:10", "20:10"]],
            tasks=[self.task("A", "2026-12-28T21:00:00+08:00", chunk=45)],
        )
        normalized = normalize_input(raw)
        result = solve(normalized)
        block = result["blocks"][0]
        self.assertEqual((block["start"][11:16], block["end"][11:16]), ("19:15", "20:00"))
        self.assertEqual(block["reserved_minutes"], 45)
        self.assertTrue(verify_result(normalized, result)["ok"])

    def test_cross_midnight_2345_to_0030_stays_one_continuous_chunk(self):
        raw = self.make_raw(
            now="2026-12-28T23:30:00+08:00",
            available=[["2026-12-28", "23:45", "00:30"]],
            tasks=[self.task("N", "2026-12-29T00:40:00+08:00", chunk=45)],
        )
        normalized = normalize_input(raw)
        result = solve(normalized)
        self.assertEqual(result["status"], "feasible")
        self.assertTrue(verify_result(normalized, result)["ok"])
        block = result["blocks"][0]
        self.assertEqual(block["start"], "2026-12-28T23:45:00+08:00")
        self.assertEqual(block["end"], "2026-12-29T00:30:00+08:00")
        self.assertEqual(result["finish"], "2026-12-29T00:30:00+08:00")
        self.assertEqual(result["finish_minutes"], tm.parse_aware_iso("2026-12-29T00:30:00+08:00"))
        self.assertEqual(len(result["blocks"]), 1)

    def test_zero_estimate_date_only_and_overdue_are_distinct_data_gaps(self):
        raw = self.make_raw(
            tasks=[
                self.task("ZERO", "2026-12-28T20:00:00+08:00", chunk=0),
                self.task("DATE", "2026-12-29"),
                {
                    **self.task("DATE_DICT", "2026-12-28T23:59:59+08:00"),
                    "deadline": {"at": "2026-12-28T23:59:59+08:00", "precision": "date"},
                },
                self.task("LATE", "2026-12-28T18:00:00+08:00", chunk=30),
            ],
        )
        normalized = normalize_input(raw)
        self.assertEqual(normalized.tasks, [])
        self.assertEqual(normalized.coverage()["included"], 0)
        self.assertEqual(normalized.coverage()["unknown"], 3)
        self.assertEqual(normalized.coverage()["overdue"], 1)
        missing = {item["task_id"]: item for item in normalized.missing}
        self.assertEqual(missing["ZERO"]["reason"], "estimate_missing")
        self.assertEqual(missing["DATE"]["reason"], "deadline_date_only")
        self.assertEqual(missing["DATE_DICT"]["reason"], "deadline_date_only")
        self.assertEqual(normalized.overdue[0]["task_id"], "LATE")
        self.assertEqual(normalized.overdue[0]["reason"], "overdue_deadline")

    def test_partial_data_and_feasibility_are_returned_together(self):
        raw = self.make_raw(
            available=[["2026-12-28", "19:00", "22:30"]],
            tasks=[
                self.task("A", "2026-12-28T20:00:00+08:00", chunk=15),
                self.task("ZERO", "2026-12-28T21:00:00+08:00", chunk=0),
            ],
        )
        normalized = normalize_input(raw)
        result = solve(normalized)
        self.assertEqual(result["status"], "feasible")
        self.assertEqual(normalized.coverage()["included"], 1)
        self.assertEqual(normalized.coverage()["unknown"], 1)
        evaluation = evaluate_stop(normalized, stop_day="2026-12-28", at="20:00")
        explanation = build_explanation(normalized, evaluation)
        self.assertIn("排得下", explanation["headline"])
        self.assertIn("另有 1 项资料不足未纳入", explanation["reason"])
        self.assertTrue(explanation["coverage_note"])
        self.assertTrue(verify_result(normalized, evaluation["proposal"], stop=evaluation["stop"])["ok"])


class TestFailuresAndVerification(PlannerCase):
    def test_timeout_found_vs_not_found_are_different_from_infeasible(self):
        normalized = normalize_input(load_acceptance())
        zero = solve(normalized, options=SolveOptions(max_nodes=0, time_limit_s=5))
        self.assertEqual(zero["status"], "unknown")
        self.assertEqual(zero["proof"], "timeout")
        self.assertIsNone(zero["finish"])
        self.assertEqual(zero["blocks"], [])
        self.assertTrue(verify_result(normalized, zero)["ok"])
        partial = solve(normalized, options=SolveOptions(max_nodes=5, time_limit_s=5))
        self.assertEqual(partial["status"], "feasible")
        self.assertEqual(partial["proof"], "timeout")
        self.assertFalse(partial["optimal"])
        self.assertEqual(partial["finish_local"], "20:15")
        self.assertEqual(len(partial["blocks"]), 4)
        self.assertTrue(verify_result(normalized, partial)["ok"])
        # Budget 5 found a feasible arrangement; it must not
        # be advertised as optimal, while a truly exhausted 13 nodes is optimal.
        self.assertLess(partial["stats"]["nodes"], result_nodes := solve(normalized)["stats"]["nodes"])
        self.assertEqual(result_nodes, 13)

    def test_feasible_but_unproved_message_is_not_called_earliest_or_infeasible(self):
        normalized = normalize_input(load_acceptance())
        # At 6 nodes the sample's first full assignment is 20:15 but nodes<13
        # so optimality is not proved.
        partial = solve(normalized, options=SolveOptions(max_nodes=6, time_limit_s=5))
        self.assertEqual(partial["status"], "feasible")
        self.assertEqual(partial["proof"], "timeout")
        self.assertFalse(partial["optimal"])
        self.assertEqual(partial["finish_local"], "20:15")
        evaluation = {
            "baseline": partial,
            "proposal": partial,
            "requested": {
                "feasible": True,
                "status": "feasible",
                "proof": "timeout",
                "optimal": False,
                "stop_at": None,
                "at": None,
                "stop_minute": None,
                "extend_minutes": None,
                "fixed_after_stop": [],
                "fully_free": True,
            },
            "conflicts": [],
            "repairs": [],
        }
        explanation = build_explanation(normalized, evaluation)
        self.assertIn("可能还能更早", explanation["headline"])
        self.assertNotIn("排不下", explanation["headline"])
        self.assertNotIn("资料不足", explanation["headline"])

    def test_timeout_no_solution_message_is_computation_incomplete(self):
        normalized = normalize_input(load_acceptance())
        evaluation = evaluate_stop(
            normalized,
            stop_day="2026-12-28",
            at="20:00",
            options=SolveOptions(max_nodes=0, time_limit_s=5),
        )
        self.assertEqual(evaluation["baseline"]["status"], "unknown")
        self.assertEqual(evaluation["proposal"]["status"], "unknown")
        self.assertIsNone(evaluation["requested"]["feasible"])
        self.assertIsNone(evaluation["requested"]["extend_minutes"])
        explanation = build_explanation(normalized, evaluation)
        self.assertIn("计算未完成", explanation["headline"])
        self.assertNotIn("排不下", explanation["headline"])
        self.assertNotIn("资料不足", explanation["headline"])

    def test_same_input_same_options_is_byte_reproducible(self):
        normalized = normalize_input(load_acceptance())
        first = solve(normalized)
        second = solve(normalize_input(load_acceptance()))
        self.assertEqual(first, second)
        self.assertEqual(
            json.dumps(first, ensure_ascii=False, sort_keys=True),
            json.dumps(second, ensure_ascii=False, sort_keys=True),
        )
        third = solve(normalized, options=SolveOptions(max_nodes=200_000, time_limit_s=5))
        self.assertEqual(first, third)
        ev1 = evaluate_stop(normalized, stop_day="2026-12-28", at="20:00")
        ev2 = evaluate_stop(normalized, stop_day="2026-12-28", at="20:00")
        self.assertEqual(ev1, ev2)

    def test_verifier_rejects_tampered_time_duration_duplicate_segment_and_omission(self):
        normalized = normalize_input(load_acceptance())
        result = solve(normalized)
        self.assertTrue(verify_result(normalized, result)["ok"])

        moved = copy.deepcopy(result)
        block = moved["blocks"][0]
        for key in ("start", "end", "grid_start", "grid_end"):
            block[key] = _shift_iso(block[key], 60)
        block["start_minute"] += 60
        block["end_minute"] += 60
        self.assertFalse(verify_result(normalized, moved)["ok"])

        shortened = copy.deepcopy(result)
        target = next(b for b in shortened["blocks"] if b["block_id"] == "B:1")
        target["end"] = _shift_iso(target["end"], -15)
        target["end_minute"] -= 15
        self.assertFalse(verify_result(normalized, shortened)["ok"])

        duplicated = copy.deepcopy(result)
        b1 = next(b for b in duplicated["blocks"] if b["block_id"] == "B:1")
        for index, item in enumerate(duplicated["blocks"]):
            if item["block_id"] == "B:2":
                duplicated["blocks"][index] = copy.deepcopy(b1)
                break
        self.assertFalse(verify_result(normalized, duplicated)["ok"])

        omitted = copy.deepcopy(result)
        omitted["blocks"] = [b for b in omitted["blocks"] if b["task_id"] != "C"]
        self.assertFalse(verify_result(normalized, omitted)["ok"])

        forged_empty = copy.deepcopy(result)
        forged_empty["blocks"] = []
        self.assertFalse(verify_result(normalized, forged_empty)["ok"])

        with self.assertRaises(VerificationError):
            assert_valid_schedule(normalized, moved)

    def test_verifier_rejects_unopened_deadline_busy_and_moved_fixed_block_violations(self):
        normalized = normalize_input(load_acceptance())
        result = solve(normalized)

        closed = copy.deepcopy(normalized)
        closed.available = []
        self.assertFalse(verify_schedule(closed, result["blocks"])["ok"])

        busy_n = copy.deepcopy(normalized)
        busy_n.busy.append({
            "id": "new",
            "title": "临时插入",
            "start": tm.parse_aware_iso("2026-12-28T19:05:00+08:00"),
            "end": tm.parse_aware_iso("2026-12-28T19:10:00+08:00"),
            "kind": "fixed",
            "source_refs": [],
        })
        self.assertFalse(verify_result(busy_n, result)["ok"])

        tight_deadline = copy.deepcopy(normalized)
        b_task = next(t for t in tight_deadline.tasks if t["id"] == "B")
        b_task["effective_deadline"] = tm.parse_aware_iso("2026-12-28T21:00:00+08:00")
        self.assertFalse(verify_result(tight_deadline, result)["ok"])

        raw = self.make_raw(
            now="2026-12-28T18:00:00+08:00",
            available=[["2026-12-28", "19:00", "21:00"]],
            tasks=[
                self.task(
                    "FIXED",
                    "2026-12-28T21:00:00+08:00",
                    chunk=30,
                    fixed_start="2026-12-28T19:00:00+08:00",
                    fixed_end="2026-12-28T19:30:00+08:00",
                )
            ],
        )
        fixed_normalized = normalize_input(raw)
        fixed_result = solve(fixed_normalized)
        self.assertTrue(verify_result(fixed_normalized, fixed_result)["ok"])
        self.assertTrue(fixed_result["blocks"][0]["locked"])
        moved_fixed = copy.deepcopy(fixed_result)
        block = moved_fixed["blocks"][0]
        for key in ("start", "end", "grid_start", "grid_end"):
            block[key] = _shift_iso(block[key], 30)
        block["start_minute"] += 30
        block["end_minute"] += 30
        self.assertFalse(verify_result(fixed_normalized, moved_fixed)["ok"])

    def test_invalid_inputs_are_located_validation_errors(self):
        cases = [
            ("naive-now", {"now": "2026-12-28T18:45:00"}),
            ("too-large-buffer", {"buffer_minutes": 999}),
            ("negative-estimate", {"tasks": [self.task("X", "2026-12-28T20:00:00+08:00", chunk=-1)]}),
            ("duplicate-id", {
                "tasks": [
                    self.task("X", "2026-12-28T20:00:00+08:00"),
                    self.task("X", "2026-12-28T21:00:00+08:00"),
                ]
            }),
            ("bad-release", {"tasks": [self.task("X", "2026-12-28T20:00:00+08:00", release_at="tomorrow")]}),
            ("break-unsupported", {"break_minutes": 15}),
        ]
        for label, override in cases:
            with self.subTest(label=label):
                with self.assertRaises(ValidationError) as ctx:
                    normalize_input(self.make_raw(**override))
                self.assertTrue(ctx.exception.errors)
                self.assertTrue(all("field" in item and "message" in item for item in ctx.exception.errors))
        with self.assertRaises(ValidationError):
            apply_scenario(load_acceptance(), {"id": "bad", "patch": {"unknown": 1}})


class TestRandomCrossCheck(PlannerCase):
    @staticmethod
    def _parse(text: str) -> int:
        return int(datetime.fromisoformat(text).astimezone(TZ).timestamp() // 60)

    @staticmethod
    def _cell_round_up(value: int, grid: int) -> int:
        return -((-value) // grid) * grid

    @staticmethod
    def _cell_round_down(value: int, grid: int) -> int:
        return (value // grid) * grid

    def _reference_earliest(self, raw: dict) -> int | None:
        """Independent brute force; no planner imports or candidate-mask logic."""
        grid = raw["grid_minutes"]
        now = self._parse(raw["now"])
        now_min = self._cell_round_up(now, grid)
        busy = [(self._parse(item["start"]), self._parse(item["end"])) for item in raw.get("busy", [])]
        allowed: set[int] = set()
        for day_text, start_text, end_text in raw["available"]:
            day = date.fromisoformat(day_text)
            start = int(datetime.combine(day, time.fromisoformat(start_text), tzinfo=TZ).timestamp() // 60)
            end = int(datetime.combine(day, time.fromisoformat(end_text), tzinfo=TZ).timestamp() // 60)
            if end <= start:
                end += 1440
            cursor = self._cell_round_up(start, grid)
            while cursor + grid <= end:
                if cursor >= now_min and not any(cursor < be and bs < cursor + grid for bs, be in busy):
                    allowed.add(cursor)
                cursor += grid
        jobs: list[list[tuple[int, int]]] = []
        for task in raw["tasks"]:
            chunk = task["chunk_minutes"]
            cells = (chunk + grid - 1) // grid
            lower = now_min
            if task.get("release_at"):
                lower = max(lower, self._cell_round_up(self._parse(task["release_at"]), grid))
            upper = self._cell_round_down(self._parse(task["deadline"]), grid)
            options: list[tuple[int, int]] = []
            for start in sorted(allowed):
                if start < lower or start + cells * grid > upper:
                    continue
                if all(start + i * grid in allowed for i in range(cells)):
                    options.append((start, start + chunk))
            if not options:
                return None
            for _ in range(task["chunk_count"]):
                jobs.append(options)
        if not jobs:
            return now_min
        best: int | None = None
        target_day = datetime.fromtimestamp(now * 60, TZ).date()

        def visit(index: int, intervals: list[tuple[int, int]]) -> None:
            nonlocal best
            if index == len(jobs):
                finish = now_min
                for start, end in intervals:
                    if datetime.fromtimestamp(start * 60, TZ).date() == target_day:
                        finish = max(finish, end)
                if best is None or finish < best:
                    best = finish
                return
            for start, end in jobs[index]:
                if any(start < old_end and old_start < end for old_start, old_end in intervals):
                    continue
                intervals.append((start, end))
                visit(index + 1, intervals)
                intervals.pop()

        visit(0, [])
        return best

    def _random_case(self, rng: random.Random) -> dict:
        raw = self.make_raw(now="2026-12-28T18:45:00+08:00")
        windows = []
        # Random grid-aligned availability windows across two days.
        day1_starts = ["19:00", "19:15", "19:30", "20:00"]
        day1 = rng.choice(day1_starts)
        end1_min = rng.choice([20 * 60 + 45, 21 * 60, 21 * 60 + 30])
        start1_min = int(day1[:2]) * 60 + int(day1[3:])
        if end1_min <= start1_min:
            end1_min = start1_min + 60
        windows.append(["2026-12-28", day1, tm.clock_text(end1_min)])
        if rng.random() < 0.8:
            start2_min = rng.choice([14 * 60, 14 * 60 + 15, 15 * 60 - 30])
            windows.append(["2026-12-29", tm.clock_text(start2_min), tm.clock_text(start2_min + rng.choice([60, 90, 120]))])
        if rng.random() < 0.85:
            start3_min = rng.choice([19 * 60, 19 * 60 + 15, 19 * 60 + 30])
            windows.append(["2026-12-29", tm.clock_text(start3_min), tm.clock_text(start3_min + rng.choice([60, 75, 90, 120]))])
        raw["available"] = windows
        count_tasks = rng.choice([2, 3])
        deadlines = [
            "2026-12-28T20:00:00+08:00",
            "2026-12-28T20:45:00+08:00",
            "2026-12-28T21:15:00+08:00",
            "2026-12-29T15:00:00+08:00",
            "2026-12-29T16:00:00+08:00",
            "2026-12-29T19:30:00+08:00",
            "2026-12-29T20:30:00+08:00",
            "2026-12-29T21:00:00+08:00",
        ]
        tasks = []
        jobs_left = 4
        for index in range(count_tasks):
            deadline = rng.choice(deadlines)
            chunk = rng.choice([15, 30, 45, 60])
            max_chunks = min(2, jobs_left - (count_tasks - index - 1))
            chunk_count = rng.choice([1, max_chunks]) if max_chunks >= 1 else 1
            jobs_left -= chunk_count
            release_at = None
            if rng.random() < 0.35:
                # Pick a grid-aligned release before the chosen deadline.
                deadline_abs = self._parse(deadline)
                release_options = []
                for day_text, start_text, _ in windows:
                    candidate = self._parse(f"{day_text}T{start_text}:00+08:00")
                    if candidate + chunk <= deadline_abs:
                        release_options.append(candidate)
                if release_options:
                    release_at = tm.iso_text(rng.choice(release_options))
            tasks.append(self.task(f"T{index}", deadline, chunk=chunk, count=chunk_count, release_at=release_at))
        raw["tasks"] = tasks
        if rng.random() < 0.45:
            day_text, start_text, _ = rng.choice(windows)
            start_abs = self._parse(f"{day_text}T{start_text}:00+08:00")
            offset = rng.randrange(0, 3) * 15
            duration = rng.choice([15, 30])
            raw["busy"] = [{
                "id": "busy",
                "title": "固定占用",
                "start": tm.iso_text(start_abs + offset),
                "end": tm.iso_text(start_abs + offset + duration),
            }]
        return raw

    def test_twenty_deterministic_random_cases_match_independent_bruteforce(self):
        rng = random.Random(20261228)
        feasible_count = 0
        infeasible_count = 0
        for case_index in range(20):
            raw = self._random_case(rng)
            expected = self._reference_earliest(raw)
            normalized = normalize_input(raw)
            result = solve(normalized, options=SolveOptions(max_nodes=100_000, time_limit_s=3))
            with self.subTest(case=case_index, expected=expected):
                self.assertTrue(verify_result(normalized, result)["ok"])
                if expected is None:
                    infeasible_count += 1
                    self.assertEqual(result["status"], "infeasible")
                    self.assertEqual(result["proof"], "exhaustive_grid")
                    self.assertEqual(result["blocks"], [])
                else:
                    feasible_count += 1
                    self.assertEqual(result["status"], "feasible")
                    self.assertEqual(result["finish_minutes"], expected)
                    self.assertTrue(verify_schedule(normalized, result["blocks"])["ok"])
        self.assertGreater(feasible_count, 0)
        self.assertGreater(infeasible_count, 0)


if __name__ == "__main__":
    unittest.main()
