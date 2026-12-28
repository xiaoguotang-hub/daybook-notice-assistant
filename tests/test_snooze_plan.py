"""Regression tests for #05: 稍后 must land on the nearest unfinished plan period.

Covers plain plans, adopted plan.segments and scheduled study.parts, single and
bulk snooze, short/custom snooze and the official-time protection.  Only a
disposable SQLite database and an ephemeral local port are used.
"""
from __future__ import annotations

import unittest
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch

from notice_app import reminders
from notice_app.planner import execution
from notice_app.store import SHANGHAI
from tests import test_planner_m2_service as fixture
from tests.test_planner_api import manual_task, point

NOON = datetime(2026, 12, 26, 12, 0, tzinfo=SHANGHAI)
SEG1 = "2026-12-26T10:00:00+08:00"
SEG2 = "2026-12-26T14:00:00+08:00"
STUDY1 = "2026-12-26T19:00:00+08:00"
STUDY2 = "2026-12-26T21:00:00+08:00"
LATE_DEADLINE = point("2026-12-28T18:00:00+08:00")
EXAM = point("2027-01-06T23:59:59+08:00", "date")


@contextmanager
def frozen_clock(when):
    """Freeze datetime.now for the HTTP server and Store's own timestamps."""

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz) if tz else when.replace(tzinfo=None)

    with patch("notice_app.server.datetime", Frozen), patch("notice_app.store.datetime", Frozen):
        yield


def segment_plan():
    """Adopted plan: first segment already over at NOON, next one at 14:00."""
    return {
        "at": SEG1,
        "minutes": 60,
        "adoption": "adopt-1",
        "original_limit": LATE_DEADLINE["at"],
        "rule": {},
        "segments": [
            {"at": SEG1, "minutes": 60},
            {"at": SEG2, "minutes": 60},
        ],
        "work": {"total": 120, "done": 0, "spent": 0, "limit": LATE_DEADLINE["at"]},
    }


def study_plan():
    """Scheduled preparation: original plan.at is 15:00, study parts start 19:00."""
    return {
        "at": "2026-12-26T15:00:00+08:00",
        "minutes": 1500,
        "study": {
            "done": 0,
            "parts": [
                {"at": STUDY1, "minutes": 60},
                {"at": STUDY2, "minutes": 60},
            ],
            "scheduled": True,
            "token": "study-token",
            "limit": "2027-01-05T00:00:00+08:00",
        },
    }


def in_progress_plan():
    """First segment 11:00-13:00 is in progress at NOON; the next one starts 14:00."""
    return {
        "at": "2026-12-26T11:00:00+08:00",
        "minutes": 120,
        "adoption": "adopt-2",
        "original_limit": LATE_DEADLINE["at"],
        "rule": {},
        "segments": [
            {"at": "2026-12-26T11:00:00+08:00", "minutes": 120},
            {"at": SEG2, "minutes": 60},
        ],
        "work": {"total": 180, "done": 0, "spent": 0, "limit": LATE_DEADLINE["at"]},
    }


class SnoozePlanTest(unittest.TestCase):
    """Uses the M2 HTTP fixture (temporary DB + ephemeral port)."""

    setUp = fixture.M2ServiceTest.setUp
    tearDown = fixture.M2ServiceTest.tearDown
    seed = fixture.M2ServiceTest.seed
    request = fixture.M2ServiceTest.request

    def task(self, tid):
        code, payload = self.request("GET", "/api/state")
        self.assertEqual(code, 200)
        return next(task for task in payload["tasks"] if task["id"] == tid)

    def snooze(self, tid, **body):
        return self.request("POST", f"/api/tasks/{tid}/snooze", body)

    def bulk(self, ids, **body):
        return self.request("POST", "/api/tasks/bulk", {"ids": ids, "action": "snooze", **body})

    def test_segments_single_snooze_stops_at_next_segment(self):
        self.seed([manual_task("seg", "分段报告", deadline=LATE_DEADLINE)], {"seg": segment_plan()})
        with frozen_clock(NOON):
            shown = self.task("seg")
            self.assertEqual(shown["plan"]["at"], SEG2)  # the page already showed 14:00
            self.assertEqual(shown["snooze_limit"], SEG2)
            self.assertEqual(self.store.get_task("seg")["plan"]["at"], SEG1)  # display did not rewrite storage
            code, payload = self.snooze("seg", hours=24)
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["task"]["snoozed_until"], SEG2)
            self.assertTrue(payload["task"]["snooze_active"])
            raw = self.store.get_task("seg")
            self.assertEqual(raw["snoozed_until"], SEG2)
            self.assertNotIn("seg", [c["id"] for c in execution.review(self.store, NOON)["cards"]])
            self.assertEqual(reminders.due_reminders([raw], NOON), [])
            self.ctx.planner_now = NOON
            code, context = self.request("GET", "/api/planner/context?days=7")
            self.assertEqual(code, 200)
            code, blocked = self.request("POST", "/api/planner/progress", {
                "operation": "complete", "task_id": "seg", "at": SEG2, "minutes": 60,
                "confirm": True, "input_revision": context["input_revision"],
            })
            self.assertEqual(code, 409, blocked)  # execution entry is snoozed at noon
            self.assertIsNone(self.store.get_task("seg")["plan"]["segments"][1].get("result"))
        afternoon = datetime(2026, 12, 26, 14, 0, tzinfo=SHANGHAI)
        with frozen_clock(afternoon):
            self.ctx.planner_now = afternoon
            shown = self.task("seg")
            self.assertFalse(shown["snooze_active"])
            self.assertEqual(shown["plan"]["at"], SEG2)
            raw = self.store.get_task("seg")
            hits = reminders.due_reminders([raw], afternoon)
            self.assertTrue(any(x["slot"] == "plan" and x["at"] == SEG2 for x in hits), hits)
            self.assertIn("seg", [c["id"] for c in execution.review(self.store, afternoon)["cards"]])
            code, context = self.request("GET", "/api/planner/context?days=7")
            self.assertEqual(code, 200)
            self.assertIn("seg", [c["id"] for c in context["execution"]["cards"]])
            code, progressed = self.request("POST", "/api/planner/progress", {
                "operation": "complete", "task_id": "seg", "at": SEG2, "minutes": 60,
                "confirm": True, "input_revision": context["input_revision"],
            })
            self.assertEqual(code, 200, progressed)
            self.assertEqual(self.store.get_task("seg")["plan"]["segments"][1]["result"], "complete")

    def test_plain_plan_single_snooze_stops_at_plan_start(self):
        self.seed(
            [manual_task("plain", "普通计划", deadline=LATE_DEADLINE)],
            {"plain": {"at": SEG2, "minutes": 60}},
        )
        with frozen_clock(NOON):
            shown = self.task("plain")
            self.assertEqual(shown["plan"]["at"], SEG2)
            self.assertEqual(shown["snooze_limit"], SEG2)
            code, payload = self.snooze("plain", hours=24)
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["task"]["snoozed_until"], SEG2)

    def test_started_period_allows_short_snooze_but_still_guards_the_next_one(self):
        self.seed(
            [manual_task("nowseg", "进行中的分段", deadline=LATE_DEADLINE)],
            {"nowseg": in_progress_plan()},
        )
        with frozen_clock(NOON):
            shown = self.task("nowseg")
            self.assertEqual(shown["plan"]["at"], "2026-12-26T11:00:00+08:00")
            self.assertEqual(shown["snooze_limit"], SEG2)
            code, payload = self.snooze("nowseg", hours=0.25)
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["task"]["snoozed_until"], "2026-12-26T12:15:00+08:00")
            self.assertEqual(self.snooze("nowseg", clear=True)[0], 200)
            code, payload = self.snooze("nowseg", hours=24)
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["task"]["snoozed_until"], SEG2)

    def test_study_parts_snooze_stops_at_next_study_part(self):
        self.seed(
            [manual_task("exam", "考试复习", status="event", event_start=EXAM)],
            {"exam": study_plan()},
        )
        with frozen_clock(NOON):
            shown = self.task("exam")
            # Original plan.at (15:00) is not the next work period: study parts start 19:00.
            self.assertEqual(shown["plan"]["at"], STUDY1)
            self.assertEqual(shown["plan"]["minutes"], 1500)
            self.assertEqual(shown["snooze_limit"], STUDY1)
            code, payload = self.snooze("exam", hours=24)
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["task"]["snoozed_until"], STUDY1)

    def test_official_deadline_still_caps_snooze(self):
        guard = point("2026-12-26T14:30:00+08:00")
        self.seed([manual_task("guard", "正式截止保护", deadline=guard)], {"guard": segment_plan()})
        with frozen_clock(NOON):
            self.assertEqual(self.task("guard")["snooze_limit"], "2026-12-26T13:30:00+08:00")
            code, payload = self.snooze("guard", hours=24)
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["task"]["snoozed_until"], "2026-12-26T13:30:00+08:00")
            at = datetime(2026, 12, 26, 13, 30, tzinfo=SHANGHAI)
            raw = self.store.get_task("guard")
            hits = reminders.due_reminders([raw], at)
            self.assertTrue(any(x["task_id"] == "guard" and x["slot"] == "1h" for x in hits), hits)

    def test_deadline_inside_one_hour_refuses_snooze(self):
        soon = point("2026-12-26T12:30:00+08:00")
        self.seed([manual_task("soon", "马上截止", deadline=soon)], {"soon": {"at": SEG2, "minutes": 30}})
        with frozen_clock(NOON):
            self.assertEqual(self.task("soon")["snooze_limit"], "2026-12-26T11:30:00+08:00")
            code, payload = self.snooze("soon", hours=24)
            self.assertEqual(code, 400, payload)
            self.assertIsNone(self.store.get_task("soon")["snoozed_until"])

    def test_short_and_custom_snooze_return_actual_time(self):
        self.seed(
            [manual_task("plain", "普通计划", deadline=LATE_DEADLINE)],
            {"plain": {"at": SEG2, "minutes": 60}},
        )
        with frozen_clock(NOON):
            code, payload = self.snooze("plain", hours=0.25)
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["task"]["snoozed_until"], "2026-12-26T12:15:00+08:00")
            self.assertEqual(self.snooze("plain", clear=True)[0], 200)
            code, payload = self.snooze("plain", until="2026-12-26T13:30:00+08:00")
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["task"]["snoozed_until"], "2026-12-26T13:30:00+08:00")
            self.assertEqual(self.snooze("plain", clear=True)[0], 200)
            code, payload = self.snooze("plain", until="2026-12-26T18:00:00+08:00")
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["task"]["snoozed_until"], SEG2)  # actual time, clamped
            self.assertEqual(self.snooze("plain", clear=True)[0], 200)
            self.assertEqual(self.snooze("plain", hours=0)[0], 400)
            self.assertEqual(self.snooze("plain", hours=721)[0], 400)
            self.assertEqual(self.snooze("plain", until="2026-12-26T12:00:00+08:00")[0], 400)
            self.assertEqual(self.snooze("plain", until="2026-12-26T13:00:00")[0], 400)

    def test_bulk_snooze_uses_same_next_period_rules(self):
        self.seed(
            [
                manual_task("a", "分段", deadline=LATE_DEADLINE),
                manual_task("b", "普通", deadline=LATE_DEADLINE),
                manual_task("exam", "考试复习", status="event", event_start=EXAM),
            ],
            {
                "a": segment_plan(),
                "b": {"at": "2026-12-26T16:00:00+08:00", "minutes": 30},
                "exam": study_plan(),
            },
        )
        expected = {"a": SEG2, "b": "2026-12-26T16:00:00+08:00", "exam": STUDY1}
        ids = ["a", "b", "exam"]
        with frozen_clock(NOON):
            code, payload = self.bulk(ids, hours=24)
            self.assertEqual(code, 200, payload)
            got = {item["id"]: item["snoozed_until"] for item in payload["snoozed"]}
            self.assertEqual(got, expected)
            for tid, until in expected.items():
                self.assertEqual(self.store.get_task(tid)["snoozed_until"], until)
            code, undone = self.request(
                "POST", "/api/tasks/bulk", {"ids": ids, "action": "undo", "undo": payload["undo"]}
            )
            self.assertEqual(code, 200, undone)
            self.assertTrue(all(self.store.get_task(tid)["snoozed_until"] is None for tid in ids))

            code, payload = self.bulk(["a", "b"], hours=1)
            self.assertEqual(code, 200, payload)
            self.assertEqual(
                {item["id"]: item["snoozed_until"] for item in payload["snoozed"]},
                {"a": "2026-12-26T13:00:00+08:00", "b": "2026-12-26T13:00:00+08:00"},
            )
            self.request("POST", "/api/tasks/bulk", {"ids": ["a", "b"], "action": "undo", "undo": payload["undo"]})

            code, payload = self.bulk(["a", "b"], until="2026-12-26T18:00:00+08:00")
            self.assertEqual(code, 200, payload)
            self.assertEqual(
                {item["id"]: item["snoozed_until"] for item in payload["snoozed"]},
                {"a": SEG2, "b": "2026-12-26T16:00:00+08:00"},
            )
            self.request("POST", "/api/tasks/bulk", {"ids": ["a", "b"], "action": "undo", "undo": payload["undo"]})

    def test_bulk_snooze_is_atomic_when_any_task_cannot_be_snoozed(self):
        self.seed(
            [
                manual_task("a", "分段", deadline=LATE_DEADLINE),
                manual_task("soon", "马上截止", deadline=point("2026-12-26T12:45:00+08:00")),
            ],
            {"a": segment_plan(), "soon": {"at": SEG2, "minutes": 30}},
        )
        with frozen_clock(NOON):
            code, payload = self.bulk(["a", "soon"], hours=24)
            self.assertEqual(code, 400, payload)
            self.assertIsNone(self.store.get_task("a")["snoozed_until"])
            self.assertIsNone(self.store.get_task("soon")["snoozed_until"])


if __name__ == "__main__":
    unittest.main()
