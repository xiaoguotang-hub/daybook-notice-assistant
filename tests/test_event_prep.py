"""Premade event-preparation tasks: isolated HTTP test."""
import copy
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta

from tests import test_planner_m2_service as fixture
from tests.test_planner_api import FIXED_NOW, manual_task, point


class EventPrepTests(unittest.TestCase):
    setUp = fixture.M2ServiceTest.setUp
    tearDown = fixture.M2ServiceTest.tearDown
    seed = fixture.M2ServiceTest.seed
    request = fixture.M2ServiceTest.request

    def state(self):
        status, data = self.request("GET", "/api/state?light=1")
        self.assertEqual(status, 200, data)
        return data

    def by_id(self, data, task_id):
        return next(task for task in data["tasks"] if task["id"] == task_id)

    def test_detects_presets_and_ignores_past_events(self):
        events = [
            ("exam", "示例课程期末考试", "2027-01-06T23:59:59+08:00"),
            ("tutor", "给学生上物理家教", "2026-12-27T18:00:00+08:00"),
            ("meeting", "参加班会", "2027-01-04T19:00:00+08:00"),
            ("interview", "交换项目面签", "2027-01-08T10:00:00+08:00"),
            ("outing", "周末去机场", "2027-01-02T09:00:00+08:00"),
            ("generic", "腿部力量训练", "2027-01-07T20:00:00+08:00"),
            ("past", "过期考试", "2026-01-01T09:00:00+08:00"),
        ]
        tasks = [
            manual_task(
                key, title, status="event",
                event_start=point(at, precision="date" if key == "exam" else "datetime"),
            )
            for key, title, at in events
        ]
        self.seed(tasks)
        # Classify the fixture relative to its own clock, even after these events pass.
        with patch("notice_app.server.datetime", wraps=datetime) as clock:
            clock.now.return_value = FIXED_NOW
            state = self.state()
        self.assertEqual(
            [item["id"] for item in state["event_prep_templates"]],
            ["exam", "tutoring", "meeting", "interview", "outing", "generic"],
        )
        expected = {
            "exam": "exam", "tutor": "tutoring", "meeting": "meeting",
            "interview": "interview", "outing": "outing", "generic": "generic",
        }
        for key, wanted in expected.items():
            got = self.by_id(state, key).get("prep_suggestion")
            self.assertIsNotNone(got, key)
            self.assertEqual(got["id"], wanted)
            self.assertEqual(len(got["steps"]), 3)
        self.assertNotIn("prep_suggestion", self.by_id(state, "past"))

    def test_exam_prep_is_separate_idempotent_and_completion_keeps_event(self):
        self.seed([manual_task(
            "exam", "示例课程期末考试", status="event",
            event_start=point("2027-01-06T23:59:59+08:00", precision="date"),
        )])
        before_event = copy.deepcopy(self.store.get_task("exam"))
        before_state = self.state()
        before_tasks = len(before_state["tasks"])
        before_events = self.store.conn.execute(
            "SELECT COUNT(*) FROM task_events"
        ).fetchone()[0]

        code, result = self.request(
            "POST", "/api/tasks/exam/prepare", {"template": "exam"}
        )
        self.assertEqual(code, 200, result)
        self.assertTrue(result["created"])
        self.assertEqual(result["template_id"], "exam")
        self.assertEqual(result["label"], "考前复习")
        prep_id = result["task_id"]
        self.assertTrue(prep_id.startswith("prep_"))

        prep = self.store.get_task(prep_id)
        self.assertEqual(prep["title"], "示例课程期末考试 · 考前复习")
        self.assertEqual(prep["ai_status"], "must_do")
        self.assertEqual(prep["user_status"], "open")
        self.assertIsNone(prep["event_start"])
        self.assertEqual(len(prep["steps"]), 3)
        self.assertIn("考试范围", prep["steps"][0])
        # Preparation is estimate-only: no official deadline is copied from
        # the event/date.  The template supplies the suggested minutes.
        self.assertIsNone(prep["deadline"])
        # Creating a prep task must not touch the event itself.
        self.assertEqual(self.store.get_task("exam"), before_event)
        self.assertEqual(
            self.store.conn.execute("SELECT COUNT(*) FROM task_events").fetchone()[0],
            before_events + 1,
        )

        state = self.state()
        self.assertEqual(len(state["tasks"]), before_tasks + 1)
        event = self.by_id(state, "exam")
        self.assertEqual(event["prep_link"]["task_id"], prep_id)
        self.assertEqual(event["prep_link"]["event_label"], "考试")
        self.assertEqual(event["prep_link"]["task_title"], prep["title"])
        self.assertEqual(event["prep_link"]["user_status"], "open")
        self.assertEqual(event["prep_link"]["estimated_minutes"], 180)
        prepared = self.by_id(state, prep_id)
        self.assertEqual(prepared["prep_for"]["event_id"], "exam")
        self.assertEqual(prepared["prep_for"]["event_label"], "考试")
        self.assertEqual(prepared["prep_for"]["estimated_minutes"], 180)

        code, again = self.request(
            "POST", "/api/tasks/exam/prepare", {"template": "exam"}
        )
        self.assertEqual(code, 200, again)
        self.assertFalse(again["created"])
        self.assertEqual(again["task_id"], prep_id)
        self.assertEqual(len(self.state()["tasks"]), before_tasks + 1)

        code, done = self.request(
            "POST", f"/api/tasks/{prep_id}/status", {"status": "done"}
        )
        self.assertEqual(code, 200, done)
        after = self.state()
        event = self.by_id(after, "exam")
        self.assertEqual(event["user_status"], "open")
        self.assertEqual(event["display_status"], "event")
        self.assertEqual(event["prep_link"]["user_status"], "done")
        prepared = self.by_id(after, prep_id)
        self.assertEqual(prepared["user_status"], "done")
        self.assertEqual(prepared["prep_for"]["event_id"], "exam")

    def test_invalid_prepare_requests_and_non_events(self):
        self.seed([
            manual_task("exam", "期末考", status="event",
                        event_start=point("2027-01-06T09:00:00+08:00")),
            manual_task("todo", "买书", deadline=point("2026-12-30T09:00:00+08:00")),
            manual_task("past", "期末补考", status="event",
                        event_start=point("2026-01-06T09:00:00+08:00")),
            manual_task("closed", "会议", status="event",
                        event_start=point("2027-01-06T09:00:00+08:00"),
                        user_status="done"),
        ])
        self.assertEqual(self.request("POST", "/api/tasks/missing/prepare", {})[0], 404)
        self.assertEqual(self.request("POST", "/api/tasks/todo/prepare", {})[0], 409)
        self.assertEqual(self.request("POST", "/api/tasks/exam/prepare", {"template": "unknown"})[0], 400)
        self.assertEqual(self.request("POST", "/api/tasks/past/prepare", {})[0], 409)
        self.assertEqual(self.request("POST", "/api/tasks/closed/prepare", {})[0], 409)
        self.assertEqual(len(self.state()["tasks"]), 4)
        self.assertFalse(any(
            task["id"].startswith("prep_") for task in self.state()["tasks"]
        ))

    def test_generic_template_and_no_event_mutation_when_choice_given(self):
        self.seed([manual_task(
            "walk", "腿部力量训练", status="event",
            event_start=point("2026-12-26T20:00:00+08:00"),
        )])
        before = copy.deepcopy(self.store.get_task("walk"))
        code, result = self.request("POST", "/api/tasks/walk/prepare", {})
        self.assertEqual(code, 200, result)
        self.assertEqual(result["template_id"], "generic")
        self.assertEqual(result["label"], "准备清单")
        self.assertEqual(self.store.get_task("walk"), before)
        prep = self.store.get_task(result["task_id"])
        self.assertEqual(len(prep["steps"]), 3)
        self.assertIsNone(prep["deadline"])

    def test_deadline_free_prep_enters_planner_and_can_save_plan(self):
        self.seed([
            manual_task("exam", "示例课程期末考试", status="event",
                        event_start=point("2027-01-06T23:59:59+08:00", precision="date")),
            manual_task("normal", "普通无截止任务"),
        ])
        code, result = self.request("POST", "/api/tasks/exam/prepare", {})
        self.assertEqual(code, 200, result)
        prep_id = result["task_id"]
        prep = self.store.get_task(prep_id)
        self.assertIsNone(prep["deadline"])

        code, context = self.request("GET", "/api/planner/context?days=7")
        self.assertEqual(code, 200, context)
        self.assertIsInstance(context["suggested_available"], list)
        self.assertEqual(len(context["suggested_available"]), 7)
        included = next((item for item in context["included_tasks"] if item["task_id"] == prep_id), None)
        self.assertIsNotNone(included, context["included_tasks"])
        self.assertEqual(included["estimate_minutes"], 180)
        self.assertEqual(included["estimate_source"], "prep_template")
        self.assertEqual(included["mapped_as"], "prep_estimate_only")
        self.assertTrue(included["deadline_ignored"])
        self.assertIsNone(included["deadline"])
        missing_ids = {item["task_id"] for item in context["coverage"]["missing"]}
        self.assertNotIn(prep_id, missing_ids)
        # Ordinary deadline-less must_do tasks are still not silently scheduled.
        self.assertIn("normal", missing_ids)

        code, preview = self.request("POST", "/api/planner/preview", {
            "mode": "real", "input_revision": context["input_revision"],
            "request_id": "deadline-free-prep-plan-test",
        })
        self.assertEqual(code, 200, preview)
        self.assertIn(prep_id, {task["task_id"] for task in preview.get("tasks", [])})
        self.assertFalse(any(
            item.get("task_id") == prep_id for item in preview["coverage"].get("missing", [])
        ))

        at = "2026-12-28T19:00:00+08:00"
        code, saved = self.request("POST", f"/api/tasks/{prep_id}/plan", {
            "at": at, "minutes": 180, "expected_limit": None,
        })
        self.assertEqual(code, 200, saved)
        saved_task = saved["task"]
        self.assertEqual(saved_task["plan"]["at"], at)
        self.assertEqual(saved_task["plan"]["minutes"], 180)
        self.assertIsNone(saved_task["deadline"])
        self.assertFalse(saved_task["plan_info"]["conflict"], saved_task["plan_info"])

    def test_legacy_prep_deadlines_are_cleared_once_without_touching_event(self):
        self.seed([manual_task(
            "exam", "示例课程期末考试", status="event",
            event_start=point("2027-01-06T23:59:59+08:00", precision="date"),
        )])
        code, result = self.request("POST", "/api/tasks/exam/prepare", {})
        self.assertEqual(code, 200, result)
        prep_id = result["task_id"]
        event_before = copy.deepcopy(self.store.get_task("exam"))
        legacy_deadline = '{"at":"2026-12-26T23:59:59+08:00","raw":"12.26","precision":"date","manual":true}'
        self.store.conn.execute(
            "UPDATE tasks SET deadline_json=?, deadline_at=? WHERE id=?",
            (legacy_deadline, "2026-12-26T23:59:59+08:00", prep_id),
        )
        self.store.conn.commit()
        self.assertIsNotNone(self.store.get_task(prep_id)["deadline"])
        from notice_app import event_prep
        removed = event_prep.clear_prep_deadlines(self.store)
        self.assertEqual(removed, [prep_id])
        self.assertIsNone(self.store.get_task(prep_id)["deadline"])
        self.assertEqual(self.store.get_task("exam"), event_before)
        self.assertEqual(event_prep.clear_prep_deadlines(self.store), [])

    def test_deadline_free_prep_can_be_adopted_from_time_sandbox(self):
        self.seed([manual_task(
            "exam", "示例课程期末考试", status="event",
            event_start=point("2027-01-06T23:59:59+08:00", precision="date"),
        )])
        code, made = self.request("POST", "/api/tasks/exam/prepare", {})
        self.assertEqual(code, 200, made)
        prep_id = made["task_id"]
        code, context = self.request("GET", "/api/planner/context?days=7")
        self.assertEqual(code, 200, context)
        payload = {
            "mode": "real", "input_revision": context["input_revision"],
            "request_id": "prep-adopt-test", "availability": context["suggested_available"],
            "compare_candidates": True,
        }
        code, preview = self.request("POST", "/api/planner/preview", payload)
        self.assertEqual(code, 200, preview)
        self.assertTrue(preview["data_complete"])
        choices = preview["adoption"]["choices"]
        self.assertTrue(choices, preview["adoption"])
        body = {
            "preview": payload, "fingerprint": choices[0]["fingerprint"],
            "action_id": "prep-adopt-0001", "confirm": True,
        }
        code, applied = self.request("POST", "/api/planner/apply", body)
        self.assertEqual(code, 200, applied)
        plan = self.store.get_task(prep_id)["plan"]
        self.assertTrue(plan.get("segments"), plan)
        self.assertIsNone(plan.get("original_limit"))
        prep_state = self.by_id(self.state(), prep_id)
        self.assertFalse(prep_state.get("deadline"))
        from notice_app.insights import plan_details
        self.assertFalse(plan_details(self.store.get_task(prep_id))["conflict"])

    def test_daily_prep_materializes_independent_days_and_completion_does_not_chain(self):
        from notice_app.store import SHANGHAI
        exam_day = datetime.now(SHANGHAI).date() + timedelta(days=7)
        self.seed([manual_task(
            "exam", "示例课程期末考试", status="event",
            event_start=point(f"{exam_day}T23:59:59+08:00", precision="date"),
        )])
        code, made = self.request("POST", "/api/tasks/exam/prepare", {})
        self.assertEqual(code, 200, made)
        prep_id = made["task_id"]
        prep = self.store.get_task(prep_id)
        today = datetime.now(SHANGHAI).date()
        rule = {
            "freq": "daily", "time": None, "precision": "date", "raw": "每天",
            "series_id": prep_id, "anchor_date": today.isoformat(),
        }
        self.store.edit_task(
            prep_id, title=prep["title"], action=prep["action"], steps=prep["steps"],
            deadline=None, event_start=None, recurrence=rule,
        )
        state = self.state()
        series = [t for t in state["tasks"] if t.get("prep_for", {}).get("event_id") == "exam"]
        expected_days = [(today + timedelta(days=i)).isoformat() for i in range(8)]
        self.assertEqual(len(series), 8)
        self.assertEqual(sorted(t["recurrence"]["anchor_date"] for t in series), expected_days)
        self.assertTrue(all(t["user_status"] == "open" and t["deadline"] is None for t in series))
        self.assertTrue(all(t["recurrence"].get("independent") is True for t in series))
        self.assertTrue(all("last_next_task_id" not in t["recurrence"] for t in series))
        self.assertTrue(all(t["prep_for"]["estimated_minutes"] == 180 for t in series))
        self.assertEqual(self.by_id(state, "exam")["prep_link"]["occurrence_count"], 8)

        code, completed = self.request("POST", f"/api/tasks/{prep_id}/status", {"status": "done"})
        self.assertEqual(code, 200, completed)
        self.assertIsNone(completed["next_task"])
        after = self.state()
        self.assertEqual(len(after["tasks"]), len(state["tasks"]))
        self.assertEqual(self.by_id(after, prep_id)["user_status"], "done")
        future = [t for t in after["tasks"] if t.get("prep_for", {}).get("event_id") == "exam" and t["id"] != prep_id]
        self.assertEqual(len(future), 7)
        self.assertTrue(all(t["user_status"] == "open" for t in future))
        tomorrow = next(t for t in future if t["recurrence"]["anchor_date"] == (today + timedelta(days=1)).isoformat())
        self.assertEqual(self.by_id(after, "exam")["prep_link"]["task_id"], tomorrow["id"])

        code, undone = self.request("POST", f"/api/tasks/{prep_id}/status", {"status": "open"})
        self.assertEqual(code, 200, undone)
        reopened = self.state()
        self.assertEqual(self.by_id(reopened, prep_id)["user_status"], "open")
        self.assertEqual(self.by_id(reopened, "exam")["prep_link"]["task_id"], prep_id)
        self.assertEqual(len(reopened["tasks"]), len(after["tasks"]))

    def test_edit_prep_can_set_daily_recurrence_without_a_deadline(self):
        from unittest.mock import patch
        from notice_app.store import SHANGHAI
        from tests.helpers import FakeJSONModel
        exam_day = datetime.now(SHANGHAI).date() + timedelta(days=7)
        self.seed([manual_task(
            "exam", "示例课程期末考试", status="event",
            event_start=point(f"{exam_day}T23:59:59+08:00", precision="date"),
        )])
        code, made = self.request("POST", "/api/tasks/exam/prepare", {})
        self.assertEqual(code, 200, made)
        prep_id = made["task_id"]
        prep = self.store.get_task(prep_id)
        fake = FakeJSONModel(lambda payload, call: {
            "recurrence": {"freq": "daily", "time": None, "precision": "date", "raw": "每天"},
        })
        with patch("notice_app.server.DeepSeekClient", return_value=fake):
            code, edited = self.request("POST", f"/api/tasks/{prep_id}/edit", {
                "title": prep["title"], "action": prep["action"], "steps": prep["steps"],
                "time_text": "每天",
            })
        self.assertEqual(code, 200, edited)
        task = edited["task"]
        self.assertIsNone(task["deadline"])
        self.assertEqual(task["recurrence"]["freq"], "daily")
        self.assertEqual(task["recurrence"]["anchor_date"], datetime.now(SHANGHAI).date().isoformat())
        state = self.state()
        self.assertEqual(self.by_id(state, prep_id)["prep_for"]["event_id"], "exam")
        self.assertEqual(self.by_id(state, prep_id)["recurrence"].get("independent"), True)
        self.assertEqual(len([t for t in state["tasks"] if t.get("prep_for", {}).get("event_id") == "exam"]), 8)


if __name__ == "__main__":
    unittest.main()
