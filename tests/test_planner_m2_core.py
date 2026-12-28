from __future__ import annotations

import copy
import unittest

from notice_app.planner.acceptance import load_acceptance
from notice_app.planner.input import ValidationError
from notice_app.planner.m2_explain import build_m2_conflicts, compare_candidates
from notice_app.planner.m2_model import build_m2_model, has_m2_features
from notice_app.planner.m2_service import build_candidates, stress_report
from notice_app.planner.m2_solver import M2SolveOptions, solve_m2
from notice_app.planner.m2_verify import verify_m2_result, verify_m2_schedule
from notice_app.planner import timeutil as tm


def _iso(day: str, clock: str) -> str:
    return f"{day}T{clock}:00+08:00"


def _shift(text: str, minutes: int) -> str:
    return tm.iso_text(tm.parse_aware_iso(text) + minutes)


def _base_raw(**overrides):
    raw = {
        "version": 1,
        "locale": "zh-CN",
        "time_zone": "Asia/Shanghai",
        "now": "2026-12-28T18:45:00+08:00",
        "grid_minutes": 15,
        "buffer_minutes": 0,
        "break_minutes": 0,
        "available": [
            ["2026-12-28", "19:00", "22:30"],
            ["2026-12-29", "19:00", "22:30"],
        ],
        "tasks": [],
    }
    raw.update(overrides)
    return raw


def _task(task_id: str, deadline: str, *, title: str | None = None, **extra):
    item = {
        "id": task_id,
        "title": title or f"事项 {task_id}",
        "deadline": deadline,
        "chunk_minutes": 30,
        "chunk_count": 1,
        "release_at": None,
    }
    item.update(extra)
    return item


class TestTimetableAndFixedConstraints(unittest.TestCase):
    def test_manual_class_blocks_work_and_can_be_overridden_by_exception(self):
        raw = _base_raw(
            weekly_classes=[
                {"id": "math", "title": "高数", "weekday": 1, "start": "19:00", "end": "20:00", "location": "A101"}
            ],
            tasks=[_task("A", "2026-12-28T21:00:00+08:00", chunk_minutes=30)],
        )
        model = build_m2_model(raw)
        self.assertEqual(len(model.busy), 1)
        self.assertEqual(model.busy[0]["kind"], "course")
        self.assertEqual(model.busy[0]["location"], "A101")
        result = solve_m2(model)
        self.assertTrue(verify_m2_result(model, result)["ok"])
        self.assertEqual(result["status"], "feasible")
        self.assertEqual(result["finish_local"], "20:30")
        self.assertEqual(result["blocks"][0]["start"][11:16], "20:00")
        self.assertFalse(model.travel_enabled)

        raw2 = copy.deepcopy(raw)
        raw2["exam_weeks"] = ["2026-12-28"]
        raw2["weekly_classes"][0]["skip_exam_weeks"] = True
        model2 = build_m2_model(raw2)
        self.assertEqual(model2.busy, [])
        self.assertEqual(solve_m2(model2)["finish_local"], "19:30")

        raw3 = copy.deepcopy(raw)
        raw3["tasks"][0]["release_at"] = "2026-12-28T20:00:00+08:00"
        raw3["tasks"][0]["deadline"] = "2026-12-28T22:00:00+08:00"
        raw3["timetable_exceptions"] = [
            {"kind": "override", "date": "2026-12-28", "rule_id": "math", "start": "20:00", "end": "21:00"}
        ]
        model3 = build_m2_model(raw3)
        self.assertEqual(tm.iso_text(model3.busy[0]["start"])[11:16], "20:00")
        self.assertEqual(solve_m2(model3)["finish_local"], "21:30")

    def test_two_fixed_classes_overlap_are_both_named_in_conflict(self):
        raw = _base_raw(
            weekly_classes=[
                {"id": "c1", "title": "必修课", "weekday": 1, "start": "19:00", "end": "20:00"},
                {"id": "c2", "title": "锁定会议", "weekday": 1, "start": "19:30", "end": "20:30"},
            ],
            tasks=[_task("A", "2026-12-28T22:00:00+08:00")],
        )
        model = build_m2_model(raw)
        self.assertEqual(len(model.fixed_conflicts), 1)
        result = solve_m2(model)
        self.assertEqual(result["status"], "infeasible")
        self.assertEqual(result["proof"], "fixed_conflict")
        self.assertTrue(verify_m2_result(model, result)["ok"])
        conflicts = build_m2_conflicts(model, result=result)
        self.assertEqual(conflicts[0]["kind"], "locked_overlap")
        self.assertIn("必修课", conflicts[0]["message"])
        self.assertIn("锁定会议", conflicts[0]["message"])
        self.assertEqual(conflicts[0]["overlap_minutes"], 30)

    def test_class_location_does_not_enable_travel_unless_tasks_have_locations(self):
        raw = _base_raw(
            weekly_classes=[{"id": "c", "title": "课", "weekday": 1, "start": "19:00", "end": "20:00", "location": "A"}],
            tasks=[_task("A", "2026-12-28T22:00:00+08:00")],
        )
        model = build_m2_model(raw)
        self.assertFalse(model.travel_enabled)
        self.assertEqual(solve_m2(model)["status"], "feasible")


class TestResources(unittest.TestCase):
    def test_exclusive_resource_and_availability_window(self):
        raw = _base_raw(
            resources=[{"id": "room", "name": "研讨室", "kind": "place"}],
            resource_windows=[{"resource_id": "room", "date": "2026-12-28", "start": "19:00", "end": "20:00"}],
            tasks=[
                {"id": "A", "title": "讨论", "deadline": "2026-12-28T22:00:00+08:00", "chunk_minutes": 30, "chunk_count": 1, "release_at": None, "resources": ["room"]},
                {"id": "B", "title": "答辩", "deadline": "2026-12-28T22:00:00+08:00", "chunk_minutes": 30, "chunk_count": 1, "release_at": None, "resources": ["room"]},
            ],
        )
        model = build_m2_model(raw)
        result = solve_m2(model)
        self.assertTrue(verify_m2_result(model, result)["ok"])
        self.assertEqual(result["status"], "feasible")
        blocks = result["blocks"]
        self.assertEqual([(block["start"][11:16], block["end"][11:16]) for block in blocks], [("19:00", "19:30"), ("19:30", "20:00")])
        self.assertEqual(blocks[0]["resources"], ["room"])
        # Tamper: overlap both resource users -> verifier rejects.
        tampered = copy.deepcopy(result)
        second = tampered["blocks"][1]
        for key in ("start", "end", "grid_start", "grid_end"):
            second[key] = _shift(second[key], -15)
        second["start_minute"] -= 15
        second["end_minute"] -= 15
        self.assertFalse(verify_m2_result(model, tampered)["ok"])

        raw_big = copy.deepcopy(raw)
        raw_big["resource_windows"][0]["end"] = "19:45"
        raw_big["tasks"][0]["chunk_minutes"] = 60
        raw_big["tasks"] = [raw_big["tasks"][0]]
        model2 = build_m2_model(raw_big)
        result2 = solve_m2(model2)
        self.assertEqual(result2["status"], "infeasible")
        self.assertEqual(result2["blocked_tasks"][0]["reason"], "resource_unavailable")
        conflict = build_m2_conflicts(model2, result=result2)[0]
        self.assertEqual(conflict["kind"], "resource_unavailable")
        self.assertIn("研讨室", conflict["message"])
        self.assertIn("独占资源", conflict["message"])

    def test_resource_shortage_joint_conflict_mentions_exclusive_resource(self):
        raw = _base_raw(
            resources=[{"id": "room", "name": "研讨室", "kind": "place"}],
            resource_windows=[{"resource_id": "room", "date": "2026-12-28", "start": "19:00", "end": "20:00"}],
            tasks=[
                {"id": f"T{i}", "title": f"讨论{i}", "deadline": "2026-12-28T22:00:00+08:00", "chunk_minutes": 30, "chunk_count": 1, "release_at": None, "resources": ["room"]}
                for i in range(3)
            ],
        )
        model = build_m2_model(raw)
        result = solve_m2(model)
        self.assertTrue(verify_m2_result(model, result)["ok"])
        self.assertEqual(result["status"], "infeasible")
        conflict = build_m2_conflicts(model, result=result)[0]
        self.assertEqual(conflict["kind"], "capacity")
        self.assertIn("独占资源", conflict["message"])

    def test_unknown_resource_is_a_located_validation_error(self):
        raw = _base_raw(
            tasks=[{"id": "A", "title": "A", "deadline": "2026-12-28T22:00:00+08:00", "chunk_minutes": 30, "chunk_count": 1, "release_at": None, "resources": ["missing"]}]
        )
        with self.assertRaises(ValidationError) as caught:
            build_m2_model(raw)
        self.assertIn("A", caught.exception.errors[0]["field"])


class TestTravel(unittest.TestCase):
    def test_known_travel_time_inserts_required_gap(self):
        raw = _base_raw(
            tasks=[
                {"id": "A", "title": "宿舍事", "deadline": "2026-12-28T22:00:00+08:00", "chunk_minutes": 30, "chunk_count": 1, "release_at": None, "location": "宿舍"},
                {"id": "B", "title": "教室事", "deadline": "2026-12-28T22:00:00+08:00", "chunk_minutes": 30, "chunk_count": 1, "release_at": None, "location": "教室"},
            ],
            travel_times=[
                {"from": "宿舍", "to": "教室", "minutes": 30},
                {"from": "教室", "to": "宿舍", "minutes": 30},
            ],
        )
        model = build_m2_model(raw)
        self.assertTrue(model.travel_enabled)
        result = solve_m2(model)
        self.assertTrue(verify_m2_result(model, result)["ok"])
        self.assertEqual(result["finish_local"], "20:30")
        blocks = sorted(result["blocks"], key=lambda b: b["start_minute"])
        self.assertEqual(blocks[0]["location"], "宿舍")
        self.assertEqual(blocks[1]["start"][11:16], "20:00")

    def test_transit_uses_directed_paths_without_persisting_estimates(self):
        from notice_app.planner.m2_model import _travel_required
        raw = _base_raw(
            tasks=[{"id": key, "title": key, "deadline": "2026-12-28T22:00:00+08:00",
                    "chunk_minutes": 30, "chunk_count": 1, "release_at": None, "location": key}
                   for key in ("A", "C")],
            travel_times=[dict(zip(("from", "to", "minutes"), row)) for row in
                          [("A", "B", 10), ("B", "D", 0), ("D", "B", 0),
                           ("D", "C", 20), ("B", "C", 35), ("A", "E", 170), ("E", "F", 120)]],
        )
        model = build_m2_model(raw)
        dist = lambda a, b: _travel_required(True, model.travel, a, b)
        self.assertEqual(dist("A", "C"), (30, None))
        self.assertEqual(dist("B", "C"), (35, None))
        self.assertEqual(dist("C", "A"), (None, "travel_unknown"))
        self.assertEqual(dist("A", "F"), (290, None))
        self.assertNotIn(("A", "C"), model.travel)
        result = solve_m2(model)
        self.assertTrue(verify_m2_result(model, result)["ok"])
        self.assertEqual(result["finish_local"], "20:30")

    def test_missing_reverse_travel_is_not_assumed_zero(self):
        raw = _base_raw(
            tasks=[
                {"id": "A", "title": "教室优先", "deadline": "2026-12-28T19:45:00+08:00", "chunk_minutes": 30, "chunk_count": 1, "release_at": None, "location": "教室"},
                {"id": "B", "title": "宿舍随后", "deadline": "2026-12-28T20:30:00+08:00", "chunk_minutes": 30, "chunk_count": 1, "release_at": None, "location": "宿舍"},
            ],
            travel_times=[{"from": "宿舍", "to": "教室", "minutes": 15}],
        )
        model = build_m2_model(raw)
        result = solve_m2(model)
        self.assertEqual(result["status"], "infeasible")
        self.assertTrue(verify_m2_result(model, result)["ok"])
        conflict = build_m2_conflicts(model, result=result)[0]
        self.assertEqual(conflict["kind"], "travel_unknown")
        self.assertIn("没有假设可以瞬移", conflict["message"])
        self.assertIn("教室优先", conflict["message"])
        self.assertIn("宿舍随后", conflict["message"])

    def test_missing_location_is_not_teleport_and_fixed_travel_conflict(self):
        raw = _base_raw(
            tasks=[
                {"id": "A", "title": "无地点", "deadline": "2026-12-28T22:00:00+08:00", "chunk_minutes": 30, "chunk_count": 1, "release_at": None},
                {"id": "B", "title": "教室", "deadline": "2026-12-28T22:00:00+08:00", "chunk_minutes": 30, "chunk_count": 1, "release_at": None, "location": "教室"},
            ],
            travel_times=[
                {"from": "宿舍", "to": "教室", "minutes": 15},
                {"from": "教室", "to": "宿舍", "minutes": 15},
            ],
        )
        model = build_m2_model(raw)
        result = solve_m2(model)
        self.assertEqual(result["status"], "infeasible")
        self.assertEqual(result["blocked_tasks"][0]["task_id"], "A")
        self.assertEqual(result["blocked_tasks"][0]["reason"], "travel_unknown")
        self.assertIn("地点", build_m2_conflicts(model, result=result)[0]["message"])

        # Two adjacent fixed items in different rooms with no travel record.
        raw2 = _base_raw(tasks=[_task("A", "2026-12-28T22:30:00+08:00")])
        raw2["busy"] = [
            {"id": "first", "title": "第一场", "start": "2026-12-28T19:00:00+08:00", "end": "2026-12-28T20:00:00+08:00", "location": "A"},
            {"id": "second", "title": "第二场", "start": "2026-12-28T20:00:00+08:00", "end": "2026-12-28T21:00:00+08:00", "location": "B"},
        ]
        raw2["travel_enabled"] = True
        model2 = build_m2_model(raw2)
        self.assertTrue(any(item["kind"] == "travel_conflict" for item in model2.fixed_conflicts))
        result2 = solve_m2(model2)
        self.assertEqual(result2["proof"], "fixed_conflict")
        self.assertTrue(verify_m2_result(model2, result2)["ok"])
        self.assertIn("第一场", result2["locked_conflicts"][0]["message"])
        self.assertIn("第二场", result2["locked_conflicts"][0]["message"])


class TestSplitsDependenciesLocks(unittest.TestCase):
    def test_splittable_partitions_respect_total_min_max_and_count(self):
        raw = _base_raw(
            tasks=[
                {
                    "id": "S",
                    "title": "可拆任务",
                    "deadline": "2026-12-28T22:00:00+08:00",
                    "estimated_minutes": 60,
                    "min_chunk_minutes": 30,
                    "max_chunk_minutes": 60,
                    "max_chunks": 3,
                    "splittable": True,
                }
            ]
        )
        model = build_m2_model(raw)
        options = model.tasks[0]["chunk_options"]
        self.assertEqual(sorted(sorted(option) for option in options), [[30, 30], [60]])
        result = solve_m2(model)
        self.assertTrue(verify_m2_result(model, result)["ok"])
        self.assertEqual(result["status"], "feasible")
        # Non-grid total uses exact integer partitions; actual minutes sum to 50.
        raw2 = copy.deepcopy(raw)
        raw2["tasks"][0].update({"estimated_minutes": 50, "min_chunk_minutes": 15, "max_chunk_minutes": 30, "max_chunks": 3})
        model2 = build_m2_model(raw2)
        options2 = model2.tasks[0]["chunk_options"]
        self.assertTrue(options2)
        for option in options2:
            self.assertEqual(sum(option), 50)
            self.assertTrue(all(15 <= part <= 30 for part in option))
            self.assertLessEqual(len(option), 3)
        self.assertIn([20, 30], [sorted(option) for option in options2])
        self.assertIn([15, 15, 20], [sorted(option) for option in options2])

    def test_non_splittable_rejects_overlong_or_impossible_split(self):
        raw = _base_raw(
            tasks=[{"id": "A", "title": "不可拆", "deadline": "2026-12-28T22:00:00+08:00", "estimated_minutes": 90, "min_chunk_minutes": 15, "max_chunk_minutes": 60, "max_chunks": 2, "splittable": False}]
        )
        with self.assertRaises(ValidationError) as caught:
            build_m2_model(raw)
        self.assertIn("不可拆", caught.exception.errors[0]["message"])

        raw2 = _base_raw(
            tasks=[{"id": "A", "title": "不可拆分", "deadline": "2026-12-28T22:00:00+08:00", "estimated_minutes": 60, "min_chunk_minutes": 40, "max_chunk_minutes": 50, "max_chunks": 1, "splittable": False}]
        )
        with self.assertRaises(ValidationError):
            build_m2_model(raw2)

    def test_dependency_precedes_successor_and_cycle_is_invalid(self):
        raw = _base_raw(
            tasks=[
                {"id": "A", "title": "先做", "deadline": "2026-12-28T22:00:00+08:00", "estimated_minutes": 60, "min_chunk_minutes": 30, "max_chunk_minutes": 60, "max_chunks": 2, "splittable": True},
                {"id": "B", "title": "后做", "deadline": "2026-12-28T22:00:00+08:00", "estimated_minutes": 30, "min_chunk_minutes": 15, "max_chunk_minutes": 30, "max_chunks": 1, "splittable": False, "depends_on": ["A"]},
            ]
        )
        model = build_m2_model(raw)
        result = solve_m2(model)
        self.assertTrue(verify_m2_result(model, result)["ok"])
        a_end = max(block["end_minute"] for block in result["blocks"] if block["task_id"] == "A")
        b_start = min(block["start_minute"] for block in result["blocks"] if block["task_id"] == "B")
        self.assertGreaterEqual(b_start, a_end)
        self.assertEqual(result["finish_local"], "20:30")  # 19:00-19:30,19:30-20:00 + B 20:00-20:30

        cycle = copy.deepcopy(raw)
        cycle["tasks"][0]["depends_on"] = ["B"]
        with self.assertRaises(ValidationError) as caught:
            build_m2_model(cycle)
        self.assertIn("cycle", {item["code"] for item in caught.exception.errors})

        unknown = copy.deepcopy(raw)
        unknown["tasks"][1]["depends_on"] = ["NOPE"]
        with self.assertRaises(ValidationError) as caught:
            build_m2_model(unknown)
        self.assertIn("NOPE", caught.exception.errors[0]["message"])

    def test_locked_blocks_deduct_once_remain_fixed_and_conflict_lists_both(self):
        raw = _base_raw(
            tasks=[
                {
                    "id": "A",
                    "title": "报告",
                    "deadline": "2026-12-28T22:00:00+08:00",
                    "estimated_minutes": 60,
                    "min_chunk_minutes": 30,
                    "max_chunk_minutes": 60,
                    "max_chunks": 2,
                    "splittable": True,
                    "location": "图书馆",
                }
            ],
            locked_blocks=[{"task_id": "A", "start": "2026-12-28T19:00:00+08:00", "end": "2026-12-28T19:30:00+08:00"}],
        )
        model = build_m2_model(raw)
        self.assertEqual(model.tasks[0]["total_minutes"], 60)
        self.assertEqual(model.tasks[0]["remaining_minutes"], 30)
        self.assertEqual(model.tasks[0]["chunk_options"], [[30]])
        result = solve_m2(model)
        self.assertTrue(verify_m2_result(model, result)["ok"])
        self.assertEqual(len(result["blocks"]), 2)
        locked = [block for block in result["blocks"] if block["locked"]]
        self.assertEqual(len(locked), 1)
        self.assertEqual(locked[0]["start"], "2026-12-28T19:00:00+08:00")
        self.assertEqual(locked[0]["end"], "2026-12-28T19:30:00+08:00")
        self.assertEqual(sum(block["real_minutes"] for block in result["blocks"]), 60)
        # Tamper a locked block -> verifier fails.
        tampered = copy.deepcopy(result)
        target = next(block for block in tampered["blocks"] if block["locked"])
        for key in ("start", "end", "grid_start", "grid_end"):
            target[key] = _shift(target[key], 30)
        target["start_minute"] += 30
        target["end_minute"] += 30
        self.assertFalse(verify_m2_result(model, tampered)["ok"])

        conflict_raw = copy.deepcopy(raw)
        conflict_raw["locked_blocks"][0].update({"start": "2026-12-28T19:10:00+08:00", "end": "2026-12-28T19:40:00+08:00"})
        conflict_raw["busy"] = [{"id": "meeting", "title": "锁定会议", "start": "2026-12-28T19:20:00+08:00", "end": "2026-12-28T20:00:00+08:00"}]
        # busy overlaps existing class window; model must not move locked work.
        conflict_model = build_m2_model(conflict_raw)
        conflict_result = solve_m2(conflict_model)
        self.assertEqual(conflict_result["status"], "infeasible")
        conflicts = build_m2_conflicts(conflict_model, result=conflict_result)
        self.assertEqual(conflicts[0]["kind"], "locked_overlap")
        self.assertIn("锁定会议", conflicts[0]["message"])
        self.assertIn("报告", conflicts[0]["message"])

    def test_locked_exceeds_estimate_and_past_lock_are_located_errors(self):
        raw = _base_raw(
            tasks=[{"id": "A", "title": "A", "deadline": "2026-12-28T22:00:00+08:00", "estimated_minutes": 30, "min_chunk_minutes": 15, "max_chunk_minutes": 30, "max_chunks": 1, "splittable": False}],
            locked_blocks=[{"task_id": "A", "start": "2026-12-28T19:00:00+08:00", "end": "2026-12-28T19:45:00+08:00"}],
        )
        with self.assertRaises(ValidationError) as caught:
            build_m2_model(raw)
        self.assertIn("超过总估时", caught.exception.errors[0]["message"])
        past = copy.deepcopy(raw)
        past["locked_blocks"][0].update({"start": "2026-12-28T18:00:00+08:00", "end": "2026-12-28T18:30:00+08:00"})
        with self.assertRaises(ValidationError) as caught2:
            build_m2_model(past)
        self.assertIn("没有移动", caught2.exception.errors[0]["message"])


class TestRecurrenceCandidatesStress(unittest.TestCase):
    def test_virtual_recurrences_dedupe_against_existing_occurrences(self):
        raw = _base_raw(
            available=[["2026-12-28", "19:00", "22:30"], ["2026-12-29", "19:00", "22:30"], ["2026-12-30", "19:00", "22:30"]],
            tasks=[
                {
                    "id": "R",
                    "title": "每日站会",
                    "deadline": "2026-12-28T20:00:00+08:00",
                    "chunk_minutes": 30,
                    "chunk_count": 1,
                    "release_at": None,
                    "recurrence": {"freq": "daily", "time": "20:00", "precision": "datetime", "series_id": "daily-1"},
                }
            ],
        )
        # A real next occurrence already exists; it must suppress the same virtual day.
        raw["tasks"].append(
            {
                "id": "R-NEXT",
                "title": "每日站会",
                "deadline": "2026-12-29T20:00:00+08:00",
                "chunk_minutes": 30,
                "chunk_count": 1,
                "release_at": None,
                "recurrence": {"freq": "daily", "time": "20:00", "precision": "datetime", "series_id": "daily-1"},
            }
        )
        model = build_m2_model(raw)
        virtual = [task for task in model.tasks if task.get("virtual")]
        self.assertTrue(virtual)
        deadlines = [task["deadline"] for task in model.tasks]
        self.assertEqual(len(deadlines), len(set(deadlines)), "formal and virtual occurrences must not double count")
        # Only occurrences strictly after the latest existing anchor are added.
        self.assertNotIn("2026-12-29T20:00:00+08:00", [task["deadline"] for task in virtual])
        self.assertTrue(any(task["deadline_iso"].startswith("2026-12-30T20:00") for task in virtual))
        self.assertGreaterEqual(model.recurrence_report["virtual_created"], 1)
        result = solve_m2(model, options=M2SolveOptions(max_nodes=200_000, time_limit_s=2))
        # Could be proven or explicitly degraded; either way verifier must accept it and no formal write exists.
        self.assertTrue(verify_m2_result(model, result)["ok"])
        if result["status"] == "feasible":
            self.assertTrue(all(block["virtual"] for block in result["blocks"] if "virtual:" in block["task_id"]))

    def test_two_candidates_and_difference_summary_on_acceptance_sample(self):
        raw = load_acceptance()
        model, candidates, comparison = build_candidates(raw, options=M2SolveOptions(max_nodes=200_000, time_limit_s=2))
        self.assertEqual([item["id"] for item in candidates], ["earliest_finish", "deadline_buffer"])
        by_id = {item["id"]: item for item in candidates}
        self.assertEqual(by_id["earliest_finish"]["finish_local"], "20:15")
        self.assertEqual(by_id["deadline_buffer"]["finish_local"], "21:15")
        self.assertTrue(by_id["earliest_finish"]["verification"]["ok"])
        self.assertTrue(by_id["deadline_buffer"]["verification"]["ok"])
        self.assertEqual(by_id["earliest_finish"]["metrics"]["min_buffer_minutes"], 0)
        self.assertEqual(by_id["deadline_buffer"]["metrics"]["min_buffer_minutes"], 45)
        self.assertTrue(comparison["different"])
        self.assertEqual(comparison["changed_task_ids"], ["B"])
        self.assertEqual(comparison["finish_delta_minutes"], -60)
        self.assertIn("晚 60 分钟", comparison["summary"])
        self.assertIn("0 分钟变为 45 分钟", comparison["summary"])
        # Independent re-verification of every candidate block.
        self.assertTrue(verify_m2_schedule(model, by_id["earliest_finish"]["blocks"])["ok"])
        self.assertTrue(verify_m2_schedule(model, by_id["deadline_buffer"]["blocks"])["ok"])
        self.assertTrue(all(block["task_id"] != "C" or not block["locked"] for block in by_id["earliest_finish"]["blocks"]))

    def test_stress_report_three_named_scenarios_not_probability(self):
        raw = load_acceptance()
        model = build_m2_model(raw)
        baseline = solve_m2(model)
        report = stress_report(raw, model, baseline)
        self.assertEqual(report["total"], 3)
        self.assertEqual(len(report["scenarios"]), 3)
        self.assertEqual({item["id"] for item in report["scenarios"]}, {"estimate_plus_15", "temporary_busy_30", "delay_next_30"})
        self.assertEqual(report["feasible_count"] + report["infeasible_count"] + report["unknown_count"], 3)
        self.assertIn(f"{report['feasible_count']}/3", report["summary"])
        self.assertNotIn("概率", report["summary"].replace("不是成功概率", ""))
        for item in report["scenarios"]:
            self.assertIn(item["feasible"], {True, False, None})
            self.assertIn(item["status"], {"feasible", "infeasible", "unknown"})
            if item["status"] == "feasible":
                self.assertTrue(item["verified"])
                self.assertIsNotNone(item["finish_local"])

    def test_timeout_truncated_and_m2_verify_tamper(self):
        raw = _base_raw(
            available=[["2026-12-28", "19:00", "22:00"]],
            tasks=[{
                "id": "S", "title": "可拆", "deadline": "2026-12-28T22:00:00+08:00",
                "estimated_minutes": 90, "min_chunk_minutes": 15, "max_chunk_minutes": 90,
                "max_chunks": 4, "splittable": True,
            }],
        )
        model = build_m2_model(raw)
        self.assertTrue(model.incomplete_reasons)
        self.assertTrue(any(text.startswith("split_options_truncated") for text in model.incomplete_reasons))
        timeout = solve_m2(model, options=M2SolveOptions(max_nodes=500, time_limit_s=2))
        self.assertEqual(timeout["status"], "feasible")
        self.assertEqual(timeout["proof"], "timeout")
        self.assertFalse(timeout["optimal"])
        self.assertTrue(verify_m2_result(model, timeout)["ok"])
        truncated = solve_m2(model, options=M2SolveOptions(max_nodes=5000, time_limit_s=2))
        self.assertEqual(truncated["status"], "feasible")
        self.assertEqual(truncated["proof"], "model_truncated")
        self.assertFalse(truncated["optimal"])
        self.assertTrue(verify_m2_result(model, truncated)["ok"])
        zero_budget = solve_m2(model, options=M2SolveOptions(max_nodes=0, time_limit_s=2))
        self.assertEqual(zero_budget["status"], "unknown")
        self.assertEqual(zero_budget["proof"], "timeout")
        self.assertTrue(verify_m2_result(model, zero_budget)["ok"])
        # M1 sample has enough slack to prove; make sure large empty-compatible model uses unknown not false.
        sample_model = build_m2_model(load_acceptance())
        big_timeout = solve_m2(sample_model, options=M2SolveOptions(max_nodes=0, time_limit_s=2))
        self.assertEqual(big_timeout["status"], "unknown")
        self.assertNotEqual(big_timeout["status"], "infeasible")

        # Verifier rejects forged proofs and bad split totals.
        forged = copy.deepcopy(truncated)
        forged["proof"] = "exhaustive_grid"
        forged["optimal"] = True
        self.assertFalse(verify_m2_result(model, forged)["ok"])
        bad = copy.deepcopy(truncated)
        bad["blocks"][0]["end"] = _shift(bad["blocks"][0]["end"], -15)
        bad["blocks"][0]["real_minutes"] -= 15
        bad["blocks"][0]["end_minute"] -= 15
        self.assertFalse(verify_m2_result(model, bad)["ok"])

    def test_has_m2_features_detects_optional_assumptions(self):
        self.assertFalse(has_m2_features(load_acceptance()))
        self.assertTrue(has_m2_features({"resources": [{"id": "r"}]}))
        self.assertTrue(has_m2_features({"tasks": [{"location": "图书馆"}]}))
        self.assertTrue(has_m2_features({"tasks": [{"splittable": True}]}))
        self.assertFalse(has_m2_features({"tasks": [{"location": ""}], "exam_weeks": [], "weekly_classes": []}))


if __name__ == "__main__":
    unittest.main()
