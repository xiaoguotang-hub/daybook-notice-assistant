"""Regressions for DEVELOPMENT_LOG #09 (local replan) and #10 (study credits)."""
import unittest
from datetime import datetime, timedelta

from notice_app import daily_instances
from tests import test_planner_m2_service as fixture
from tests import test_planner_m3 as base
from tests.test_planner_api import FIXED_NOW, manual_task, point


class ReplanTests(unittest.TestCase):
    setUp = base.AdoptionTest.setUp
    tearDown = base.AdoptionTest.tearDown
    seed = base.AdoptionTest.seed
    request = base.AdoptionTest.request
    context = base.AdoptionTest.context
    prepare = base.AdoptionTest.prepare
    apply = base.AdoptionTest.apply
    snapshot = base.AdoptionTest.snapshot

    def draft(self):
        return dict(self.payload, input_revision=self.context()["input_revision"])

    def skip(self, task_id):
        ctx = self.context()
        card = next(c for c in ctx["execution"]["cards"] if c["id"] == task_id)
        at = card["parts"][0]["at"]
        code, res = self.request("POST", "/api/planner/progress", dict(
            task_id=task_id, input_revision=ctx["input_revision"], operation="skip",
            confirm=True, at=at,
        ))
        self.assertEqual(code, 200, res)
        return at

    def preview(self, task_id, p=None, code=200):
        p = self.draft() if p is None else p
        status, res = self.request("POST", "/api/planner/progress", dict(
            task_id=task_id, input_revision=p["input_revision"], operation="preview",
            confirm=True, preview=p, short_tail=True,
        ))
        self.assertEqual(status, code, res)
        return res, p

    def replan(self, task_id, p, fingerprint, code=200):
        status, res = self.request("POST", "/api/planner/progress", dict(
            task_id=task_id, input_revision=p["input_revision"], operation="replan",
            confirm=True, preview=p, short_tail=True, fingerprint=fingerprint,
        ))
        self.assertEqual(status, code, res)
        return res

    @staticmethod
    def minutes(parts):
        return sum(part["minutes"] for part in parts)

    @staticmethod
    def assert_no_overlap(test, parts, start="2026-12-26T19:00:00+08:00",
                          end="2026-12-26T21:45:00+08:00"):
        ordered = sorted(parts, key=lambda part: part["at"])
        floor = datetime.fromisoformat(start)
        ceiling = datetime.fromisoformat(end)
        previous_end = None
        for part in ordered:
            begin = datetime.fromisoformat(part["at"])
            finish = begin + timedelta(minutes=part["minutes"])
            test.assertGreaterEqual(begin, floor, part)
            test.assertLessEqual(finish, ceiling, part)
            if previous_end is not None:
                test.assertGreaterEqual(begin, previous_end, (previous_end, part))
            previous_end = finish

    def test_both_first_segments_skipped_can_replan_and_other_gap_is_shown(self):
        self.prepare(count=2)
        self.apply()
        self.skip("A")
        self.skip("B")
        ctx = self.context()
        cards = {c["id"]: c for c in ctx["execution"]["cards"]}
        self.assertEqual((cards["A"]["left"], cards["B"]["left"]), (60, 30))
        self.assertEqual(cards["B"]["parts"], [])
        self.assertEqual(
            {m["task_id"] for m in ctx["coverage"]["missing"] if m["reason"] == "adoption_elapsed"},
            {"A", "B"},
        )

        before = self.snapshot()
        res, p = self.preview("A")
        self.assertEqual(self.snapshot(), before, "预览重排不得写库")
        self.assertEqual(self.minutes(res["parts"]), 60)
        self.assertEqual([(g["task_id"], g["unplaced_minutes"]) for g in res["other_gaps"]],
                         [("B", 30)])

        self.replan("A", p, res["fingerprint"])
        ctx = self.context()
        cards = {c["id"]: c for c in ctx["execution"]["cards"]}
        self.assertEqual((cards["A"]["done"], cards["A"]["left"]), (0, 60))
        self.assertEqual(self.minutes(cards["A"]["parts"]), 60)
        self.assertEqual(cards["B"]["left"], 30)
        self.assertEqual(
            {m["task_id"] for m in ctx["coverage"]["missing"] if m["reason"] == "adoption_elapsed"},
            {"B"},
        )

        res_b, p_b = self.preview("B")
        self.assertEqual(self.minutes(res_b["parts"]), 30)
        self.assertEqual(res_b["other_gaps"], [])
        self.replan("B", p_b, res_b["fingerprint"])
        ctx = self.context()
        cards = {c["id"]: c for c in ctx["execution"]["cards"]}
        self.assertEqual(self.minutes(cards["A"]["parts"]), 60)
        self.assertEqual(self.minutes(cards["B"]["parts"]), 30)
        self.assertFalse([m for m in ctx["coverage"]["missing"] if m["reason"] == "adoption_elapsed"])
        self.assert_no_overlap(self, cards["A"]["parts"] + cards["B"]["parts"])
        self.assertEqual(self.minutes(cards["A"]["parts"] + cards["B"]["parts"]), 90)
        self.assertEqual(self.store.get_task("A")["plan"]["work"]["done"], 0)
        self.assertEqual(self.store.get_task("B")["plan"]["work"]["done"], 0)

    def test_partial_progress_survives_local_replan_and_failure_keeps_original(self):
        self.prepare(count=2)
        self.apply()
        ctx = self.context()
        card = next(c for c in ctx["execution"]["cards"] if c["id"] == "A")
        at = card["parts"][0]["at"]
        code, res = self.request("POST", "/api/planner/progress", dict(
            task_id="A", input_revision=ctx["input_revision"], operation="partial",
            confirm=True, at=at, minutes=12,
        ))
        self.assertEqual(code, 200, res)
        self.skip("B")
        ctx = self.context()
        cards = {c["id"]: c for c in ctx["execution"]["cards"]}
        self.assertEqual((cards["A"]["done"], cards["A"]["left"], cards["A"]["spent"]), (12, 48, 12))

        # A failed local repair never touches the original plan.
        before = self.snapshot()
        draft = self.draft()
        draft["availability"] = [["2026-12-26", "19:00", "19:15"]]
        self.preview("A", draft, code=409)
        self.assertEqual(self.snapshot(), before)

        res, p = self.preview("A")
        self.assertEqual(self.minutes(res["parts"]), 48)
        self.assertEqual([(g["task_id"], g["unplaced_minutes"]) for g in res["other_gaps"]],
                         [("B", 30)])
        before = self.snapshot()
        self.replan("A", p, "tampered", code=409)
        self.assertEqual(self.snapshot(), before)
        self.replan("A", p, res["fingerprint"])
        ctx = self.context()
        cards = {c["id"]: c for c in ctx["execution"]["cards"]}
        self.assertEqual((cards["A"]["done"], cards["A"]["left"], cards["A"]["spent"]), (12, 48, 12))
        self.assertEqual(self.minutes(cards["A"]["parts"]), 48)

        res_b, p_b = self.preview("B")
        self.replan("B", p_b, res_b["fingerprint"])
        ctx = self.context()
        cards = {c["id"]: c for c in ctx["execution"]["cards"]}
        self.assertEqual(self.minutes(cards["A"]["parts"]), 48)
        self.assertEqual(self.minutes(cards["B"]["parts"]), 30)
        self.assert_no_overlap(self, cards["A"]["parts"] + cards["B"]["parts"])

    def test_fixed_event_is_protected_while_another_task_is_replanned(self):
        self.prepare(count=2)
        self.apply()
        self.seed([manual_task("E", "固定考试", status="event",
                               event_start=point("2026-12-26T20:00:00+08:00"))])
        self.skip("A")
        self.skip("B")
        ctx = self.context()
        p = dict(self.payload, input_revision=ctx["input_revision"], durations={"E": 30})
        res, p = self.preview("A", p)
        self.assertEqual(self.minutes(res["parts"]), 60)
        fixed_start = datetime.fromisoformat("2026-12-26T20:00:00+08:00")
        fixed_end = fixed_start + timedelta(minutes=30)
        for part in res["parts"]:
            begin = datetime.fromisoformat(part["at"])
            finish = begin + timedelta(minutes=part["minutes"])
            self.assertFalse(begin < fixed_end and finish > fixed_start, part)
        self.replan("A", p, res["fingerprint"])
        ctx = self.context()
        p = dict(self.payload, input_revision=ctx["input_revision"], durations={"E": 30})
        res_b, p = self.preview("B", p)
        self.replan("B", p, res_b["fingerprint"])
        ctx = self.context()
        cards = {c["id"]: c for c in ctx["execution"]["cards"]}
        for part in cards["A"]["parts"] + cards["B"]["parts"]:
            begin = datetime.fromisoformat(part["at"])
            finish = begin + timedelta(minutes=part["minutes"])
            self.assertFalse(begin < fixed_end and finish > fixed_start, part)
        self.assertEqual(self.minutes(cards["A"]["parts"] + cards["B"]["parts"]), 90)

    def test_locked_segment_survives_multi_task_gap_replan(self):
        self.seed([manual_task(i, "报告" + i, deadline=point("2026-12-26T22:00:00+08:00"))
                   for i in "AB"], {"A": {"minutes": 45}})
        ctx = self.context()
        payload = dict(
            mode="real", days=7, input_revision=ctx["input_revision"],
            availability=[["2026-12-26", "19:00", "22:00"]],
            changes=[dict(op="stop_work", date="2026-12-26", at="21:45")],
            task_rules={i: dict(estimated_minutes=60 if i == "A" else 30,
                                min_chunk_minutes=30, max_chunk_minutes=30,
                                max_chunks=2, splittable=True) for i in "AB"},
            locked_blocks=[dict(task_id="A", start="2026-12-26T21:00:00+08:00",
                                end="2026-12-26T21:30:00+08:00")],
            compare_candidates=True, stress=True,
        )
        code, result = self.request("POST", "/api/planner/preview", payload)
        self.assertEqual(code, 200, result)
        choice = result["adoption"]["choices"][0]
        code, applied = self.request("POST", "/api/planner/apply", dict(
            action_id="lock-replan-test-1", confirm=True, preview=payload,
            fingerprint=choice["fingerprint"],
        ))
        self.assertEqual(code, 200, applied)
        self.payload = payload
        ctx = self.context()
        card_a = next(c for c in ctx["execution"]["cards"] if c["id"] == "A")
        locked = [part for part in card_a["parts"] if part.get("locked")]
        self.assertTrue(locked, card_a["parts"])
        at = next(part["at"] for part in card_a["parts"] if not part.get("locked"))
        code, res = self.request("POST", "/api/planner/progress", dict(
            task_id="A", input_revision=ctx["input_revision"], operation="skip",
            confirm=True, at=at,
        ))
        self.assertEqual(code, 200, res)
        self.skip("B")
        res, p = self.preview("A")
        self.assertEqual(self.minutes(res["parts"]), 60)
        for part in locked:
            self.assertIn(part, res["parts"])
        self.assertEqual([g["task_id"] for g in res["other_gaps"]], ["B"])
        self.replan("A", p, res["fingerprint"])
        ctx = self.context()
        card_a = next(c for c in ctx["execution"]["cards"] if c["id"] == "A")
        for part in locked:
            self.assertIn(part, card_a["parts"])


class PrepReplanTests(unittest.TestCase):
    setUp = fixture.M2ServiceTest.setUp
    tearDown = fixture.M2ServiceTest.tearDown
    seed = fixture.M2ServiceTest.seed
    request = fixture.M2ServiceTest.request
    snapshot = fixture.M2ServiceTest.snapshot

    def test_linked_prep_replan_keeps_association_and_stops_before_exam(self):
        exam_start = "2026-12-27T15:00:00+08:00"
        self.seed([manual_task("exam", "材料力学期末考试", status="event",
                               event_start=point(exam_start))])
        code, made = self.request("POST", "/api/tasks/exam/prepare", {})
        self.assertEqual(code, 200, made)
        prep_id = made["task_id"]
        code, context = self.request("GET", "/api/planner/context?days=7")
        self.assertEqual(code, 200)
        included = next(t for t in context["included_tasks"] if t["task_id"] == prep_id)
        self.assertEqual(included["planning_horizon_end"], exam_start)
        payload = dict(
            mode="real", input_revision=context["input_revision"], request_id="prep-replan-test",
            availability=[["2026-12-26", "19:00", "22:00"],
                          ["2026-12-27", "09:00", "15:00"],
                          ["2026-12-27", "16:00", "22:00"]],
            durations={"exam": 60}, compare_candidates=True, stress=True,
            task_rules={prep_id: dict(estimated_minutes=180, min_chunk_minutes=30,
                                      max_chunk_minutes=60, max_chunks=3, splittable=True)},
        )
        code, preview = self.request("POST", "/api/planner/preview", payload)
        self.assertEqual(code, 200, preview)
        self.assertTrue(preview["data_complete"], preview["coverage"].get("missing"))
        for choice in preview["adoption"]["choices"]:
            for part in choice["entries"][0]["parts"]:
                end = datetime.fromisoformat(part["at"]) + timedelta(minutes=part["minutes"])
                self.assertLessEqual(end, datetime.fromisoformat(exam_start), part)
        choice = preview["adoption"]["choices"][0]
        code, applied = self.request("POST", "/api/planner/apply", dict(
            preview=payload, fingerprint=choice["fingerprint"],
            action_id="prep-replan-adopt-1", confirm=True,
        ))
        self.assertEqual(code, 200, applied)
        code, context = self.request("GET", "/api/planner/context?days=7")
        card = next(c for c in context["execution"]["cards"] if c["id"] == prep_id)
        first = card["parts"][0]["at"]
        code, skipped = self.request("POST", "/api/planner/progress", dict(
            task_id=prep_id, input_revision=context["input_revision"], operation="skip",
            confirm=True, at=first,
        ))
        self.assertEqual(code, 200, skipped)
        code, context = self.request("GET", "/api/planner/context?days=7")
        draft = dict(payload, input_revision=context["input_revision"])
        before = self.snapshot()
        body = dict(task_id=prep_id, input_revision=context["input_revision"],
                    operation="preview", confirm=True, preview=draft, short_tail=True)
        code, res = self.request("POST", "/api/planner/progress", body)
        self.assertEqual(code, 200, res)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(sum(p["minutes"] for p in res["parts"]), 180)
        for part in res["parts"]:
            end = datetime.fromisoformat(part["at"]) + timedelta(minutes=part["minutes"])
            self.assertLessEqual(end, datetime.fromisoformat(exam_start), part)
        code, saved = self.request("POST", "/api/planner/progress", dict(
            body, operation="replan", fingerprint=res["fingerprint"],
        ))
        self.assertEqual(code, 200, saved)
        task = self.store.get_task(prep_id)
        self.assertEqual(sum(p["minutes"] for p in task["plan"]["segments"]), 180)
        self.assertEqual(task["plan"]["work"]["done"], 0)
        for part in task["plan"]["segments"]:
            end = datetime.fromisoformat(part["at"]) + timedelta(minutes=part["minutes"])
            self.assertLessEqual(end, datetime.fromisoformat(exam_start), part)

    def test_first_preview_does_not_schedule_prep_after_exam(self):
        self.seed([manual_task("exam", "材料力学期末考试", status="event",
                               event_start=point("2026-12-27T15:00:00+08:00"))])
        code, made = self.request("POST", "/api/tasks/exam/prepare", {})
        self.assertEqual(code, 200, made)
        prep_id = made["task_id"]
        code, context = self.request("GET", "/api/planner/context?days=7")
        payload = dict(
            mode="real", input_revision=context["input_revision"],
            availability=[["2026-12-27", "16:00", "22:00"]],
            durations={"exam": 60},
        )
        code, preview = self.request("POST", "/api/planner/preview", payload)
        self.assertEqual(code, 200, preview)
        scheduled = [
            part for choice in preview.get("adoption", {}).get("choices", [])
            for part in choice["entries"][0]["parts"]
        ]
        self.assertFalse(scheduled, "考后时段不能排入准备任务")
        self.assertEqual(preview["status"], "infeasible")


class StudyCreditTests(unittest.TestCase):
    setUp = fixture.M2ServiceTest.setUp
    tearDown = fixture.M2ServiceTest.tearDown
    seed = fixture.M2ServiceTest.seed
    request = fixture.M2ServiceTest.request

    def setup_event(self):
        self.ctx.planner_now = FIXED_NOW.replace(hour=14, minute=0)
        self.seed(
            [manual_task("exam", "材料力学期末考试", status="event",
                         event_start=point("2027-01-06T23:59:59+08:00", "date"))],
            {"exam": dict(at="2026-12-26T15:00:00+08:00", minutes=1500)},
        )
        code, made = self.request("POST", "/api/tasks/exam/prepare", {})
        self.assertEqual(code, 200, made)
        self.prep_id = made["task_id"]
        prep = self.store.get_task(self.prep_id)
        self.store.edit_task(
            self.prep_id, title=prep["title"], action=prep["action"], steps=prep["steps"],
            deadline=None, event_start=None,
            recurrence=dict(freq="daily", time=None, precision="date", raw="每天",
                            series_id=self.prep_id, anchor_date="2026-12-26"),
            at=self.ctx.planner_now.isoformat(timespec="seconds"),
        )
        daily_instances.ensure_daily_occurrences(self.store, now=self.ctx.planner_now)
        self.occ = {
            task["recurrence"]["anchor_date"]: task["id"]
            for task in self.store.list_tasks()
            if isinstance(task.get("recurrence"), dict)
            and task["recurrence"].get("series_id") == self.prep_id
        }
        self.assertEqual(len(self.occ), 8)

    def context(self):
        code, data = self.request("GET", "/api/planner/context?days=7")
        self.assertEqual(code, 200, data)
        return data

    def row(self):
        data = self.context()
        row = next(item for item in data["preparation"] if item["id"] == "exam")
        return row, data

    def choose(self, mode="counted"):
        row, data = self.row()
        source = row["credit_sources"][0]
        code, res = self.request("POST", "/api/planner/preparation", dict(
            task_id="exam", input_revision=data["input_revision"], confirm=True,
            operation="credit_mode", source_key=source["key"], mode=mode,
        ))
        self.assertEqual(code, 200, res)
        return res

    def status(self, task_id, value):
        code, res = self.request("POST", f"/api/tasks/{task_id}/status", {"status": value})
        self.assertEqual(code, 200, res)
        return res

    def progress(self, done, code=200):
        row, data = self.row()
        status, res = self.request("POST", "/api/planner/preparation", dict(
            task_id="exam", input_revision=data["input_revision"], confirm=True,
            operation="progress", done=done,
        ))
        self.assertEqual(status, code, res)
        return res

    def partial(self, occurrence_id, minutes, code=200):
        row, data = self.row()
        status, res = self.request("POST", "/api/planner/preparation", dict(
            task_id="exam", input_revision=data["input_revision"], confirm=True,
            operation="credit", occurrence_id=occurrence_id, minutes=minutes,
        ))
        self.assertEqual(status, code, res)
        return res

    def undo(self):
        row, data = self.row()
        code, res = self.request("POST", "/api/planner/preparation", dict(
            task_id="exam", input_revision=data["input_revision"], confirm=True,
            operation="undo",
        ))
        self.assertEqual(code, 200, res)

    def test_cleared_single_prep_has_no_dead_link_or_duplicate_action(self):
        self.ctx.planner_now = FIXED_NOW.replace(hour=14, minute=0)
        self.seed([manual_task("exam", "材料力学期末考试", status="event",
                               event_start=point("2027-01-06T23:59:59+08:00", "date"))], {})
        url = "/api/tasks/exam/prepare"
        code, made = self.request("POST", url, {})
        self.assertEqual(code, 200, made)
        self.status(made["task_id"], "done")
        self.store.bulk([made["task_id"]], "clear_done")
        state = self.request("GET", "/api/state?light=1")[1]
        event = next(t for t in state["tasks"] if t["id"] == "exam")
        self.assertNotIn("prep_link", event)
        self.assertNotIn("prep_suggestion", event)
        self.assertEqual(self.request("POST", url, {})[0], 409)
        self.assertEqual(len(self.store.list_tasks()), 2)

    def test_clearing_completed_prep_preserves_credits_and_the_next_occurrence(self):
        self.setup_event()
        self.choose("counted")
        today = self.occ["2026-12-26"]
        self.status(today, "done")
        token = self.store.bulk([today], "clear_done")
        daily_instances.ensure_daily_occurrences(self.store, now=self.ctx.planner_now)
        state = self.request("GET", "/api/state?light=1")[1]
        tasks = {task["id"]: task for task in state["tasks"]}
        self.assertNotIn(today, tasks)
        self.assertEqual(tasks["exam"]["study_credit"]["done"], 180)
        self.assertEqual(tasks["exam"]["prep_link"]["task_id"], self.occ["2026-12-27"])
        self.assertEqual(self.row()[0]["credited"], 180)
        self.store.bulk([today], "undo", token)
        self.assertEqual(self.row()[0]["credited"], 180)
        token = self.store.bulk([today], "restore_done")
        self.assertEqual(self.row()[0]["credited"], 0)
        self.store.bulk([today], "undo", token)
        self.assertEqual(self.row()[0]["credited"], 180)

    def test_explicit_choice_counts_daily_completion_once_with_undo_and_partial(self):
        self.setup_event()
        row, _ = self.row()
        self.assertEqual((row["done"], row["left"], row["credited"], row["manual_done"]),
                         (0, 1500, 0, 0))
        source = row["credit_sources"][0]
        self.assertIsNone(source["mode"])
        self.assertEqual((source["estimate_minutes"], source["occurrence_count"]), (180, 8))

        self.choose("counted")
        row, _ = self.row()
        self.assertEqual(row["credit_sources"][0]["mode"], "counted")
        self.assertEqual((row["done"], row["left"]), (0, 1500))

        today = self.occ["2026-12-26"]
        self.status(today, "done")
        row, _ = self.row()
        self.assertEqual((row["done"], row["left"], row["credited"], row["manual_done"]),
                         (180, 1320, 180, 0))
        # Completing the same occurrence again must not deduct 180 twice.
        self.status(today, "done")
        self.assertEqual(self.row()[0]["left"], 1320)
        state = self.request("GET", "/api/state?light=1")[1]
        event = next(task for task in state["tasks"] if task["id"] == "exam")
        self.assertEqual(event["study_credit"]["done"], 180)
        self.assertEqual(event["study_credit"]["left"], 1320)
        self.assertEqual(event["study_credit"]["sources"][0]["mode"], "counted")
        occurrence = next(task for task in state["tasks"] if task["id"] == today)
        self.assertEqual(occurrence["study_credit_task"]["credited_minutes"], 180)

        ctx = self.context()
        code, preview = self.request("POST", "/api/planner/preview", dict(
            mode="real", input_revision=ctx["input_revision"], days=7,
            availability=ctx["suggested_available"], compare_candidates=True, stress=True,
        ))
        self.assertEqual(code, 200, preview)
        prow = next(item for item in preview["preparation"] if item["id"] == "exam")
        self.assertEqual((prow["done"], prow["credited"], prow["left"]), (180, 180, 1320))
        self.assertEqual(sum(part["minutes"] for part in prow["parts"]) + prow["shortfall"], 1320)

        self.progress(240)
        row, _ = self.row()
        self.assertEqual((row["done"], row["credited"], row["manual_done"], row["left"]),
                         (240, 180, 60, 1260))
        self.undo()
        row, _ = self.row()
        self.assertEqual((row["done"], row["credited"], row["manual_done"], row["left"]),
                         (180, 180, 0, 1320))

        self.status(today, "open")
        row, _ = self.row()
        self.assertEqual((row["done"], row["left"], row["credited"]), (0, 1500, 0))

        self.partial(today, 60)
        row, _ = self.row()
        self.assertEqual((row["done"], row["left"], row["credited"]), (60, 1440, 60))
        self.partial(today, 120)
        self.assertEqual(self.row()[0]["left"], 1380)
        self.undo()
        self.assertEqual(self.row()[0]["left"], 1440)
        self.partial(today, 180, code=400)
        self.partial(today, -1, code=400)

        self.status(today, "done")
        row, _ = self.row()
        self.assertEqual((row["done"], row["left"], row["credited"]), (180, 1320, 180))
        self.status(today, "open")
        row, _ = self.row()
        self.assertEqual((row["done"], row["credited"]), (60, 60))
        self.partial(today, 0)
        self.assertEqual(self.row()[0]["left"], 1500)

    def test_legacy_records_are_not_merged_until_choice_and_checklist_is_excluded(self):
        self.setup_event()
        self.progress(40)
        today = self.occ["2026-12-26"]
        self.status(today, "done")
        self.seed([manual_task("ticket", "打印准考证", deadline=point("2027-01-05T20:00:00+08:00"))])
        self.status("ticket", "done")
        row, _ = self.row()
        self.assertEqual((row["done"], row["left"], row["credited"], row["manual_done"]),
                         (40, 1460, 0, 40))
        self.assertIsNone(row["credit_sources"][0]["mode"])

        self.choose("counted")
        row, _ = self.row()
        self.assertEqual((row["done"], row["left"], row["credited"], row["manual_done"]),
                         (40, 1460, 0, 40))
        tomorrow = self.occ["2026-12-27"]
        self.status(tomorrow, "done")
        row, _ = self.row()
        self.assertEqual((row["done"], row["left"], row["credited"], row["manual_done"]),
                         (220, 1280, 180, 40))
        state = self.request("GET", "/api/state?light=1")[1]
        event = next(task for task in state["tasks"] if task["id"] == "exam")
        self.assertEqual(event["plan"]["study"]["done"], 220)
        self.assertEqual(event["plan"]["study"]["credited"], 180)
        self.assertEqual(event["plan"]["study"]["manual_done"], 40)
        self.status(tomorrow, "done")
        self.assertEqual(self.row()[0]["left"], 1280)

        self.seed([manual_task("ticket2", "打印准考证（独立清单）",
                               deadline=point("2027-01-05T20:00:00+08:00"))])
        self.status("ticket2", "done")
        self.assertEqual(self.row()[0]["left"], 1280)

        self.choose("separate")
        row, _ = self.row()
        self.assertEqual((row["done"], row["left"], row["credited"]), (40, 1460, 0))
        self.status(self.occ["2026-12-28"], "done")
        self.assertEqual(self.row()[0]["left"], 1460)
        self.choose("counted")
        self.assertEqual(self.row()[0]["left"], 1460)
        self.status(tomorrow, "open")
        self.status(tomorrow, "done")
        self.assertEqual(self.row()[0]["left"], 1280)

    def test_credit_choice_must_be_explicit_and_partial_validates(self):
        self.setup_event()
        today = self.occ["2026-12-26"]
        row, data = self.row()
        source = row["credit_sources"][0]
        base = dict(task_id="exam", input_revision=data["input_revision"], confirm=True,
                    operation="credit_mode", source_key=source["key"])
        code, res = self.request("POST", "/api/planner/preparation", dict(base, mode="auto"))
        self.assertEqual(code, 400, res)
        code, res = self.request("POST", "/api/planner/preparation", dict(base, mode="counted"))
        self.assertEqual(code, 200, res)
        self.choose("counted")
        code, res = self.request("POST", "/api/planner/preparation", dict(
            task_id="exam", input_revision=self.row()[1]["input_revision"], confirm=True,
            operation="credit", occurrence_id="not-a-prep", minutes=30,
        ))
        self.assertEqual(code, 409, res)
        self.partial(today, 120)
        self.status(today, "done")
        self.partial(today, 30, code=409)
        self.assertEqual(self.row()[0]["left"], 1320)
        code, res = self.request("POST", "/api/planner/preparation", dict(
            task_id="exam", input_revision=self.row()[1]["input_revision"], confirm=True,
            operation="credit_mode", source_key="series:missing", mode="counted",
        ))
        self.assertEqual(code, 409, res)
        self.assertEqual(self.request("GET", "/api/state?light=1")[0], 200)


if __name__ == "__main__":
    unittest.main()
