"""Recurrence lifecycle regression tests for review item #03.

Covers the inclusive end date ("到 1 月 5 日"), skip vs complete, pause / end
series, missed-occurrence recovery, linked-exam cap, and undo preserving the
edited next occurrence + preparation association.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from notice_app import daily_instances, event_prep, journal, reminders
from notice_app.recurrence import (
    RecurrenceEnded,
    advance_timepoint,
    event_occurrence_cap,
    format_recurrence,
    next_occurrence,
    normalize_recurrence,
    resolved_until_date,
    within_event_cap,
)
from notice_app.store import SHANGHAI, Store
from notice_app.reminders import ReminderWorker
from tests import test_planner_m2_service as fixture
from tests.test_planner_api import manual_task, point
from tests.test_recurrence import _rec_task


def _daily_task(task_id: str, raw: str = "每天", **extra) -> dict:
    rule = {"freq": "daily", "time": None, "precision": "date", "raw": raw,
            "series_id": task_id, **extra}
    task = _rec_task(task_id, field="deadline", rule=rule)
    task.update(deadline=None, event_start=None, status="must_do", ai_category="must_do")
    return task


def _weekly_task(task_id: str = "t_weekly", at: str = "2026-12-30T20:00:00+08:00",
                 raw: str = "每周三 20:00") -> dict:
    return _rec_task(task_id, field="event_start", at=at,
                     rule={"freq": "weekly", "weekday": 3, "time": "20:00",
                           "precision": "datetime", "raw": raw})


def _annotated(store: Store, now: datetime) -> dict[str, dict]:
    tasks = [dict(task) for task in store.list_tasks()]
    event_prep.decorate_tasks(store, tasks, now=now)
    daily_instances.annotate_series_state(store, tasks, now=now)
    return {task["id"]: task for task in tasks}


class TestRecurrenceEndDateArithmetic(unittest.TestCase):
    def test_until_parsed_from_wording_and_explicit_field(self):
        raw = normalize_recurrence({
            "freq": "daily", "time": "09:00", "raw": "从12.26开始一直到1.5 每天",
        })
        self.assertEqual(raw["until_month_day"], "01-05")
        self.assertEqual(resolved_until_date(raw, date(2026, 12, 26)), date(2027, 1, 5))
        spaced = normalize_recurrence({
            "freq": "daily", "time": "09:00", "raw": "每天 到 1 月 5 日",
        })
        self.assertEqual(resolved_until_date(spaced, date(2026, 12, 26)), date(2027, 1, 5))
        explicit = normalize_recurrence({
            "freq": "daily", "raw": "每天", "until_date": "2027-01-05",
        })
        self.assertEqual(explicit["until_date"], "2027-01-05")
        self.assertEqual(
            normalize_recurrence({"freq": "daily", "raw": "到2027年1月5日"})["until_date"],
            "2027-01-05",
        )
        # A clock range is not an end date.
        self.assertNotIn("until_month_day", normalize_recurrence({
            "freq": "daily", "time": "08:00", "raw": "每天 8:00 到 9:00",
        }))
        # Invalid dates are not guessed.
        self.assertNotIn("until_month_day", normalize_recurrence({
            "freq": "daily", "raw": "每天到2月30日",
        }))

    def test_until_can_be_cleared_even_when_raw_still_has_the_phrase(self):
        cleared = normalize_recurrence({
            "freq": "daily", "raw": "每天到1月5日", "until_date": None,
        })
        self.assertTrue(cleared["until_disabled"])
        self.assertIsNone(resolved_until_date(cleared, date(2026, 12, 26)))
        # The normalized anchor date resolves a bare month/day and drops it.
        anchored = normalize_recurrence({
            "freq": "daily", "raw": "每天到1月5日", "anchor_date": "2026-12-26",
        })
        self.assertEqual(anchored["until_date"], "2027-01-05")
        self.assertNotIn("until_month_day", anchored)

    def test_next_occurrence_includes_the_end_date_and_then_stops(self):
        rule = {"freq": "daily", "time": "09:00", "raw": "每天到1月5日"}
        anchor = datetime(2027, 1, 4, 9, 0, tzinfo=SHANGHAI)
        now = datetime(2027, 1, 4, 10, 0, tzinfo=SHANGHAI)
        self.assertEqual(next_occurrence(rule, anchor, now),
                         datetime(2027, 1, 5, 9, 0, tzinfo=SHANGHAI))
        jan5 = datetime(2027, 1, 5, 9, 0, tzinfo=SHANGHAI)
        with self.assertRaises(RecurrenceEnded):
            next_occurrence(rule, jan5, datetime(2027, 1, 5, 10, 0, tzinfo=SHANGHAI))
        point = {"raw": "每天到1月5日", "at": "2027-01-05T09:00:00+08:00",
                 "precision": "datetime"}
        with self.assertRaises(RecurrenceEnded):
            advance_timepoint(point, rule, datetime(2027, 1, 5, 10, 0, tzinfo=SHANGHAI))

        weekly = {"freq": "weekly", "weekday": 3, "time": "20:00", "raw": "每周三 到1月5日"}
        with self.assertRaises(RecurrenceEnded):
            next_occurrence(weekly, datetime(2026, 12, 30, 20, 0, tzinfo=SHANGHAI),
                            datetime(2026, 12, 30, 21, 0, tzinfo=SHANGHAI))
        weekly["until_date"] = "2027-01-06"
        self.assertEqual(
            next_occurrence(weekly, datetime(2026, 12, 30, 20, 0, tzinfo=SHANGHAI),
                            datetime(2026, 12, 30, 21, 0, tzinfo=SHANGHAI)),
            datetime(2027, 1, 6, 20, 0, tzinfo=SHANGHAI),
        )
        monthly = {"freq": "monthly", "day": 15, "time": None,
                   "raw": "每月15号", "until_date": "2027-02-15"}
        jan = datetime(2027, 1, 15, 23, 59, 59, tzinfo=SHANGHAI)
        self.assertEqual(
            next_occurrence(monthly, jan, datetime(2027, 1, 15, 23, 59, 59, tzinfo=SHANGHAI)),
            datetime(2027, 2, 15, 23, 59, 59, tzinfo=SHANGHAI),
        )
        with self.assertRaises(RecurrenceEnded):
            next_occurrence(monthly, datetime(2027, 2, 15, 23, 59, 59, tzinfo=SHANGHAI),
                            datetime(2027, 2, 15, 23, 59, 59, tzinfo=SHANGHAI))
        self.assertIn("2027-01-05", format_recurrence(
            normalize_recurrence({"freq": "daily", "until_date": "2027-01-05"})))

    def test_linked_event_cap_is_inclusive_by_date_and_time(self):
        timed = event_occurrence_cap({
            "event_start": {"at": "2027-01-06T15:00:00+08:00", "precision": "datetime"},
        })
        self.assertEqual(timed["date"], date(2027, 1, 6))
        self.assertTrue(within_event_cap(date(2027, 1, 6), datetime(2027, 1, 6, 9, 0, tzinfo=SHANGHAI), timed))
        self.assertFalse(within_event_cap(date(2027, 1, 6), datetime(2027, 1, 6, 20, 0, tzinfo=SHANGHAI), timed))
        self.assertTrue(within_event_cap(date(2027, 1, 5), None, timed))
        self.assertFalse(within_event_cap(date(2027, 1, 7), None, timed))
        date_only = event_occurrence_cap({
            "event_start": {"at": "2027-01-06T23:59:59+08:00", "precision": "date"},
        })
        self.assertTrue(within_event_cap(date(2027, 1, 6), datetime(2027, 1, 6, 23, 0, tzinfo=SHANGHAI), date_only))
        self.assertFalse(within_event_cap(date(2027, 1, 7), None, date_only))
        # The earlier of an event's deadline and start is its cap.
        cap = event_occurrence_cap({
            "deadline": {"at": "2027-01-05T18:00:00+08:00", "precision": "datetime"},
            "event_start": {"at": "2027-01-06T09:00:00+08:00", "precision": "datetime"},
        })
        self.assertEqual(cap["date"], date(2027, 1, 5))


class TestDailySeriesLifecycle(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "lifecycle.sqlite3")
        self.now = datetime(2026, 12, 26, 20, 0, tzinfo=SHANGHAI)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def _anchors(self):
        return sorted(
            anchor for task in self.store.list_tasks()
            if (anchor := (task.get("recurrence") or {}).get("anchor_date"))
        )

    def test_end_date_from_raw_is_inclusive_and_never_generates_the_next_day(self):
        self.store.save_manual_tasks([_daily_task(
            "t_end", "从12.26开始一直到1.5 每天",
        )])
        created = daily_instances.ensure_daily_occurrences(self.store, now=self.now)
        self.assertEqual(len(created), 7)
        self.assertEqual(self._anchors()[0], "2026-12-26")
        for task in self.store.list_tasks():
            self.assertEqual(task["recurrence"]["until_date"], "2027-01-05")
        # Loading on Jan 5 materialises Jan 5 (the last day) only: 1/6..1/12
        # are beyond the inclusive end and must not be created.
        jan5 = datetime(2027, 1, 5, 9, 0, tzinfo=SHANGHAI)
        created_jan5 = daily_instances.ensure_daily_occurrences(self.store, now=jan5)
        self.assertEqual(len(created_jan5), 1)
        jan5_task = self.store.get_task(created_jan5[0])
        self.assertEqual(jan5_task["recurrence"]["anchor_date"], "2027-01-05")
        self.assertNotIn("2027-01-06", self._anchors())
        # Reproduce the review: completing Jan 5 then loading Jan 6 (and the
        # rolling +1 day) still generates nothing on Jan 6.
        done = self.store.complete_task(jan5_task["id"], at="2027-01-05T20:00:00+08:00")
        self.assertIsNone(done["next_task"])
        self.assertEqual(
            daily_instances.ensure_daily_occurrences(
                self.store, now=datetime(2027, 1, 6, 9, 0, tzinfo=SHANGHAI)),
            [],
        )
        self.assertNotIn("2027-01-06", self._anchors())
        visible = _annotated(self.store, datetime(2027, 1, 6, 9, 0, tzinfo=SHANGHAI))
        self.assertFalse(any(task["series_hidden"] for task in visible.values()))

    def test_skip_only_this_day_and_all_dismissed_does_not_kill_the_series(self):
        self.store.save_manual_tasks([_daily_task("t_skip")])
        daily_instances.ensure_daily_occurrences(self.store, now=self.now)
        self.assertEqual(len(self.store.list_tasks()), 8)
        # Skipping today is local: no next created for an independent daily
        # occurrence and the pre-created future days remain open.
        skipped = self.store.set_user_status("t_skip", "dismissed", at="2026-12-26T20:05:00+08:00")
        self.assertEqual(skipped["user_status"], "dismissed")
        self.assertEqual(len(self.store.list_tasks()), 8)
        self.assertEqual(sum(1 for task in self.store.list_tasks() if task["user_status"] == "open"), 7)
        # Even after every pending occurrence was skipped (the old code had a
        # special "all dismissed -> stop forever" branch) the next day must
        # still roll the series forward.
        for task in self.store.list_tasks():
            if task["user_status"] == "open":
                self.store.skip_occurrence(task["id"], at="2026-12-26T20:06:00+08:00")
        self.assertEqual(sum(1 for task in self.store.list_tasks() if task["user_status"] == "open"), 0)
        added = daily_instances.ensure_daily_occurrences(
            self.store, now=datetime(2026, 12, 27, 9, 0, tzinfo=SHANGHAI))
        self.assertEqual(len(added), 1)
        self.assertEqual(self.store.get_task(added[0])["recurrence"]["anchor_date"], "2027-01-03")
        self.assertEqual(self.store.get_task(added[0])["user_status"], "open")

    def test_pause_blocks_generation_and_hides_without_deleting_plans_then_resumes(self):
        self.store.save_manual_tasks([_daily_task("t_pause")])
        daily_instances.ensure_daily_occurrences(self.store, now=self.now)
        tasks = self.store.list_tasks()
        planned = next(task for task in tasks if task["recurrence"]["anchor_date"] == "2026-12-28")
        self.store.save_plan(planned["id"], {"at": "2026-12-28T09:00:00+08:00", "minutes": 30})
        before_ids = {task["id"] for task in self.store.list_tasks()}
        self.store.set_series_paused("t_pause", True, at="2026-12-26T20:10:00+08:00")
        self.assertTrue(all(task["recurrence"].get("paused") is True for task in self.store.list_tasks()))
        self.assertEqual(
            daily_instances.ensure_daily_occurrences(
                self.store, now=datetime(2026, 12, 27, 9, 0, tzinfo=SHANGHAI)),
            [],
        )
        hidden = _annotated(self.store, datetime(2026, 12, 27, 9, 0, tzinfo=SHANGHAI))
        self.assertTrue(all(task["series_hidden"] for task in hidden.values()))
        # Pausing never deletes or detaches occurrences that were already
        # materialised, including the planned future occurrence.
        self.assertEqual({task["id"] for task in self.store.list_tasks()}, before_ids)
        self.assertEqual(self.store.get_task(planned["id"])["plan"]["minutes"], 30)
        self.store.set_series_paused("t_pause", False, at="2026-12-27T09:00:00+08:00")
        self.assertTrue(all("paused" not in task["recurrence"] for task in self.store.list_tasks()))
        visible = _annotated(self.store, datetime(2026, 12, 27, 9, 0, tzinfo=SHANGHAI))
        self.assertTrue(visible)
        self.assertFalse(any(task["series_hidden"] for task in visible.values()))
        self.assertIn("2027-01-03", self._anchors())
        self.assertEqual(self.store.get_task(planned["id"])["plan"]["minutes"], 30)

    def test_end_series_hides_and_stops_generation_but_restore_brings_plans_back(self):
        self.store.save_manual_tasks([_daily_task("t_ended")])
        daily_instances.ensure_daily_occurrences(self.store, now=self.now)
        planned = next(task for task in self.store.list_tasks()
                       if task["recurrence"]["anchor_date"] == "2026-12-29")
        self.store.save_plan(planned["id"], {"at": "2026-12-29T09:00:00+08:00", "minutes": 45})
        before_ids = {task["id"] for task in self.store.list_tasks()}
        self.store.set_series_ended("t_ended", True, at="2026-12-26T20:20:00+08:00")
        self.assertTrue(all(task["recurrence"].get("ended") is True for task in self.store.list_tasks()))
        self.assertEqual(
            daily_instances.ensure_daily_occurrences(
                self.store, now=datetime(2026, 12, 27, 9, 0, tzinfo=SHANGHAI)),
            [],
        )
        hidden = _annotated(self.store, datetime(2026, 12, 27, 9, 0, tzinfo=SHANGHAI))
        self.assertTrue(all(task["series_hidden"] for task in hidden.values()))
        self.assertEqual({task["id"] for task in self.store.list_tasks()}, before_ids)
        self.assertEqual(self.store.get_task(planned["id"])["plan"]["minutes"], 45)
        # A new occurrence is not generated while ended, even if a handled
        # occurrence is reopened and completed again.
        self.store.set_series_ended("t_ended", False, at="2026-12-27T09:00:00+08:00")
        visible = _annotated(self.store, datetime(2026, 12, 27, 9, 0, tzinfo=SHANGHAI))
        self.assertFalse(any(task["series_hidden"] for task in visible.values()))
        self.assertEqual(self.store.get_task(planned["id"])["plan"]["minutes"], 45)
        self.assertIn("2027-01-03", self._anchors())

    def test_set_end_date_hides_already_materialised_later_copies_and_clear_restores(self):
        self.store.save_manual_tasks([_daily_task("t_bound")])
        daily_instances.ensure_daily_occurrences(self.store, now=self.now)
        self.store.set_series_end_date("t_bound", "2027-01-01", at="2026-12-26T20:30:00+08:00")
        state = _annotated(self.store, self.now)
        hidden_anchors = sorted(task["recurrence"]["anchor_date"] for task in state.values()
                                if task["series_hidden"])
        self.assertEqual(hidden_anchors, ["2027-01-02"])
        self.assertEqual(state["t_bound"]["series_hidden"], False)
        jan1 = next(task for task in state.values()
                    if task["recurrence"]["anchor_date"] == "2027-01-01")
        self.assertEqual(jan1["series_hidden"], False)
        # Extending the end date materialises up to Jan 5 (inclusive) only.
        self.store.set_series_end_date("t_bound", "2027-01-05", at="2026-12-26T20:31:00+08:00")
        # The rolling window still ends on Jan 2 while "today" is Dec 26;
        # load on Jan 1 so the extended bound can actually be filled.
        daily_instances.ensure_daily_occurrences(
            self.store, now=datetime(2027, 1, 1, 9, 0, tzinfo=SHANGHAI))
        self.assertIn("2027-01-05", self._anchors())
        self.assertNotIn("2027-01-06", self._anchors())
        # The Jan 2 copy was only hidden; clearing restores it untouched.
        self.store.set_series_end_date("t_bound", None, at="2027-01-01T09:05:00+08:00")
        state = _annotated(self.store, self.now)
        self.assertFalse(any(task["series_hidden"] for task in state.values()))
        self.assertIn("2027-01-02", self._anchors())
        history = [event["kind"] for event in self.store.task_history("t_bound")]
        self.assertIn("user_series_end_date", history)
        with self.assertRaises(ValueError):
            self.store.set_series_end_date("t_bound", "nope")
        with self.assertRaises(ValueError):
            self.store.set_series_end_date("t_bound", "2027-02-30")

    def test_linked_exam_caps_daily_prep_occurrences(self):
        exam = _rec_task("exam", field="event_start", at="2027-01-06T15:00:00+08:00")
        exam.update(ai_category="event")
        self.store.save_manual_tasks([exam])
        prep_id = event_prep.create_prep(
            self.store, "exam", "exam", now=datetime(2026, 12, 26, 10, 0, tzinfo=SHANGHAI)
        )["task_id"]
        prep = self.store.get_task(prep_id)
        self.store.edit_task(
            prep_id, title=prep["title"], action=prep["action"], steps=prep["steps"],
            deadline=None, event_start=None,
            recurrence={"freq": "daily", "time": None, "precision": "date", "raw": "每天",
                        "series_id": prep_id, "anchor_date": "2027-01-01"},
            uncertainties=prep["uncertainties"],
        )
        created = daily_instances.ensure_daily_occurrences(
            self.store, now=datetime(2027, 1, 1, 9, 0, tzinfo=SHANGHAI))
        self.assertEqual(len(created), 5)  # Jan 2..Jan 6
        prep_tasks = [task for task in self.store.list_tasks()
                      if task["id"] == prep_id or task["id"].startswith("t_day_")]
        self.assertEqual(sorted(task["recurrence"]["anchor_date"] for task in prep_tasks),
                         ["2027-01-01", "2027-01-02", "2027-01-03", "2027-01-04",
                          "2027-01-05", "2027-01-06"])
        state = _annotated(self.store, datetime(2027, 1, 1, 9, 0, tzinfo=SHANGHAI))
        self.assertTrue(all(not task["series_hidden"] for task in state.values()))
        # Completing the exam-day occurrence creates no Jan 7 copy.
        self.store.complete_task(
            next(task["id"] for task in prep_tasks if task["recurrence"]["anchor_date"] == "2027-01-06"),
            at="2027-01-06T10:00:00+08:00",
        )
        self.assertEqual(
            daily_instances.ensure_daily_occurrences(
                self.store, now=datetime(2027, 1, 7, 9, 0, tzinfo=SHANGHAI)),
            [],
        )
        self.assertNotIn("2027-01-07", self._anchors())


class TestWeeklySeriesLifecycle(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "weekly.sqlite3")

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_bulk_clear_and_restore_do_not_spawn_or_lose_occurrences(self):
        self.store.save_manual_tasks([_weekly_task()])
        first = "t_weekly"
        second = self.store.complete_task(first, at="2026-12-30T21:00:00+08:00")["next_task"]["id"]
        third = self.store.complete_task(second, at="2027-01-06T21:00:00+08:00")["next_task"]["id"]
        ids = [second, first]
        next_before = self.store.get_task(third)
        token = self.store.bulk(ids, "clear_done")
        self.assertEqual(self.store.get_task(third), next_before)
        self.assertEqual(len(self.store.list_tasks()), 3)
        self.store.bulk(ids, "undo", token)
        self.assertEqual(self.store.get_task(third), next_before)
        from unittest.mock import patch
        with patch("notice_app.store.now_iso", return_value=self.store.get_task(second)["created_at"]):
            self.assertIsNone(self.store.bulk(ids, "restore_done"))
        self.assertIsNone(self.store.get_task(third))
        self.assertTrue(all(self.store.get_task(tid)["user_status"] == "open" for tid in ids))

    def test_bulk_restore_protects_edited_next_occurrence(self):
        self.store.save_manual_tasks([_weekly_task()])
        nxt = self.store.complete_task("t_weekly", at="2026-12-30T21:00:00+08:00")["next_task"]["id"]
        self.store.snooze_task(nxt, "2027-01-04T12:00:00+08:00")
        edited = self.store.get_task(nxt)
        self.store.bulk(["t_weekly"], "restore_done")
        self.assertEqual(self.store.get_task(nxt), edited)

    def test_skip_only_current_generates_next_and_undo_removes_untouched_next(self):
        self.store.save_manual_tasks([_weekly_task()])
        result = self.store.skip_occurrence("t_weekly", at="2026-12-30T21:00:00+08:00")
        self.assertEqual(result["task"]["user_status"], "dismissed")
        self.assertIsNotNone(result["next_task"])
        next_id = result["next_task"]["id"]
        self.assertEqual(result["next_task"]["event_start"]["at"], "2027-01-06T20:00:00+08:00")
        self.assertEqual(result["task"]["recurrence"]["last_next_task_id"], next_id)
        reopened = self.store.set_user_status("t_weekly", "open", at="2026-12-30T22:00:00+08:00")
        self.assertEqual(reopened["user_status"], "open")
        self.assertIsNone(self.store.get_task(next_id))
        self.assertNotIn("last_next_task_id", reopened["recurrence"])
        self.assertEqual(len(self.store.list_tasks()), 1)

    def test_missed_weekly_event_can_be_caught_up_completed_or_skipped(self):
        self.store.save_manual_tasks([_weekly_task()])
        # The user forgot Dec 30; on Jan 2 the occurrence is still open and
        # no future task exists yet.  "补完成并顺延" records completion now and
        # advances to the next future occurrence (skipping missed weeks).
        done = self.store.complete_task("t_weekly", at="2027-01-02T10:00:00+08:00")
        self.assertEqual(done["task"]["user_status"], "done")
        self.assertEqual(done["task"]["completed_at"], "2027-01-02T10:00:00+08:00")
        self.assertEqual(done["next_task"]["event_start"]["at"], "2027-01-06T20:00:00+08:00")
        # The next occurrence can also be skipped without faking completion.
        skipped = self.store.skip_occurrence(done["next_task"]["id"], at="2027-01-06T21:00:00+08:00")
        self.assertEqual(skipped["task"]["user_status"], "dismissed")
        self.assertEqual(skipped["next_task"]["event_start"]["at"], "2027-01-13T20:00:00+08:00")

    def test_weekly_end_date_blocks_the_next_occurrence(self):
        self.store.save_manual_tasks([_weekly_task(raw="每周三 20:00 到1月5日")])
        done = self.store.complete_task("t_weekly", at="2026-12-30T21:00:00+08:00")
        self.assertEqual(done["task"]["user_status"], "done")
        self.assertIsNone(done["next_task"])
        self.assertEqual(len(self.store.list_tasks()), 1)
        self.assertEqual(
            resolved_until_date(done["task"]["recurrence"], date(2026, 12, 30)),
            date(2027, 1, 5),
        )
        # Another series ending exactly on the candidate date still allows it.
        self.store.save_manual_tasks([_weekly_task("t_inclusive")])
        self.store.set_series_end_date("t_inclusive", "2027-01-06")
        done2 = self.store.complete_task("t_inclusive", at="2026-12-30T21:00:00+08:00")
        self.assertEqual(done2["next_task"]["event_start"]["at"], "2027-01-06T20:00:00+08:00")
        done3 = self.store.complete_task(done2["next_task"]["id"], at="2027-01-06T21:00:00+08:00")
        self.assertIsNone(done3["next_task"])

    def test_pause_and_end_stop_generation_and_restore_resumes(self):
        self.store.save_manual_tasks([_weekly_task()])
        self.store.set_series_paused("t_weekly", True, at="2026-12-30T20:30:00+08:00")
        paused = self.store.complete_task("t_weekly", at="2026-12-30T21:00:00+08:00")
        self.assertIsNone(paused["next_task"])
        self.store.set_series_paused("t_weekly", False, at="2026-12-30T21:05:00+08:00")
        self.store.set_user_status("t_weekly", "open", at="2026-12-30T21:06:00+08:00")
        again = self.store.complete_task("t_weekly", at="2026-12-30T21:07:00+08:00")
        self.assertIsNotNone(again["next_task"])
        next_id = again["next_task"]["id"]
        self.store.set_series_ended("t_weekly", True, at="2026-12-30T21:10:00+08:00")
        ended = self.store.complete_task(next_id, at="2027-01-06T21:00:00+08:00")
        self.assertIsNone(ended["next_task"])
        self.store.set_series_ended("t_weekly", False, at="2027-01-06T21:05:00+08:00")
        self.store.set_user_status(next_id, "open", at="2027-01-06T21:06:00+08:00")
        restored = self.store.complete_task(next_id, at="2027-01-06T21:07:00+08:00")
        self.assertIsNotNone(restored["next_task"])
        self.assertEqual(restored["next_task"]["event_start"]["at"], "2027-01-13T20:00:00+08:00")
        self.store.set_series_paused("t_weekly", True)
        # Ending a paused series keeps paused; restore returns to paused.
        self.assertTrue(all(task["recurrence"].get("paused") is True
                            for task in self.store.list_tasks() if task["user_status"] == "open"))


class TestUndoKeepsEditedNextAndPrepLink(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "prepundo.sqlite3")
        exam = _rec_task("exam", field="event_start", at="2027-01-20T09:00:00+08:00")
        exam.update(ai_category="event")
        self.store.save_manual_tasks([exam])
        self.prep_id = event_prep.create_prep(
            self.store, "exam", "exam", now=datetime(2026, 12, 26, 10, 0, tzinfo=SHANGHAI)
        )["task_id"]
        prep = self.store.get_task(self.prep_id)
        self.store.edit_task(
            self.prep_id, title=prep["title"], action=prep["action"], steps=prep["steps"],
            deadline=None, event_start=None,
            recurrence={"freq": "weekly", "weekday": 3, "time": None, "precision": "date",
                        "raw": "每周三", "series_id": self.prep_id,
                        "anchor_date": "2026-12-30"},
            uncertainties=prep["uncertainties"],
        )
        self.done = self.store.complete_task(
            self.prep_id, at="2026-12-30T21:00:00+08:00")
        self.next_id = self.done["next_task"]["id"]

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_undo_with_modified_next_keeps_it_and_restores_prep_association(self):
        nxt = self.store.get_task(self.next_id)
        self.store.edit_task(
            self.next_id, title=nxt["title"] + "（已改）", action=nxt["action"],
            steps=nxt["steps"], deadline=nxt["deadline"], event_start=nxt["event_start"],
            recurrence=nxt["recurrence"], uncertainties=nxt["uncertainties"],
            at="2027-01-02T10:00:00+08:00",
        )
        reopened = self.store.set_user_status(
            self.prep_id, "open", at="2027-01-03T09:00:00+08:00")
        self.assertEqual(reopened["user_status"], "open")
        self.assertEqual(reopened["recurrence"]["anchor_date"], "2026-12-30")
        # The edited next occurrence is not deleted, nor overwritten.
        kept = self.store.get_task(self.next_id)
        self.assertIsNotNone(kept)
        self.assertTrue(kept["title"].endswith("（已改）"))
        # Old occurrence is primary again and both keep prep_for so the old
        # one is visible Today (prepVisibleToday requires prep_for + anchor).
        link = event_prep.load_links(self.store)["exam"]
        self.assertEqual(link["task_id"], self.prep_id)
        self.assertIn(self.next_id, link["task_ids"])
        decorated = _annotated(self.store, datetime(2027, 1, 3, 9, 0, tzinfo=SHANGHAI))
        self.assertEqual(decorated[self.prep_id]["prep_for"]["event_id"], "exam")
        self.assertEqual(decorated[self.next_id]["prep_for"]["event_id"], "exam")
        self.assertLessEqual(
            date.fromisoformat(decorated[self.prep_id]["recurrence"]["anchor_date"]),
            date(2027, 1, 3),
        )
        # Completing the reopened occurrence again does not duplicate next.
        before = len(self.store.list_tasks())
        again = self.store.complete_task(self.prep_id, at="2027-01-03T10:00:00+08:00")
        self.assertIsNotNone(again["next_task"])
        self.assertEqual(len(self.store.list_tasks()), before)

    def test_undo_with_untouched_next_still_removes_it_and_relinks_old(self):
        reopened = self.store.set_user_status(
            self.prep_id, "open", at="2027-01-03T09:00:00+08:00")
        self.assertEqual(reopened["user_status"], "open")
        self.assertIsNone(self.store.get_task(self.next_id))
        link = event_prep.load_links(self.store)["exam"]
        self.assertEqual(link["task_id"], self.prep_id)
        self.assertNotIn(self.next_id, link.get("task_ids") or [])
        decorated = _annotated(self.store, datetime(2027, 1, 3, 9, 0, tzinfo=SHANGHAI))
        self.assertIn("prep_for", decorated[self.prep_id])
        self.assertEqual(len(self.store.list_tasks()), 2)  # exam + reopened prep

    def test_planned_next_also_counts_as_modified_on_undo(self):
        self.store.save_plan(self.next_id, {"at": "2027-01-06T09:00:00+08:00", "minutes": 45})
        self.store.set_user_status(self.prep_id, "open", at="2027-01-03T09:00:00+08:00")
        self.assertIsNotNone(self.store.get_task(self.next_id))
        self.assertEqual(self.store.get_task(self.next_id)["plan"]["minutes"], 45)
        self.assertIn("prep_for", _annotated(self.store, datetime(2027, 1, 3, 9, 0, tzinfo=SHANGHAI))[self.prep_id])

    def test_completing_the_kept_edited_next_after_undo_still_links_its_next(self):
        nxt = self.store.get_task(self.next_id)
        self.store.edit_task(
            self.next_id, title=nxt["title"] + "（已改）", action=nxt["action"],
            steps=nxt["steps"], deadline=nxt["deadline"], event_start=nxt["event_start"],
            recurrence=nxt["recurrence"], uncertainties=nxt["uncertainties"],
            at="2027-01-02T10:00:00+08:00",
        )
        self.store.set_user_status(self.prep_id, "open", at="2027-01-03T09:00:00+08:00")
        # User then completes the edited next occurrence (Jan 6) as usual.
        done = self.store.complete_task(self.next_id, at="2027-01-06T21:00:00+08:00")
        next2 = done["next_task"]
        self.assertIsNotNone(next2)
        self.assertEqual(next2["recurrence"]["anchor_date"], "2027-01-13")
        link = event_prep.load_links(self.store)["exam"]
        linked = event_prep.link_task_ids(link)
        self.assertIn(next2["id"], linked)
        decorated = _annotated(self.store, datetime(2027, 1, 3, 9, 0, tzinfo=SHANGHAI))
        self.assertIn("prep_for", decorated[next2["id"]])


class TestSeriesApi(unittest.TestCase):
    setUp = fixture.M2ServiceTest.setUp
    tearDown = fixture.M2ServiceTest.tearDown
    seed = fixture.M2ServiceTest.seed
    request = fixture.M2ServiceTest.request

    def setUp(self):
        fixture.M2ServiceTest.setUp(self)
        from tests.test_snooze_plan import frozen_clock
        from tests.test_planner_api import FIXED_NOW
        self._frozen_clock = frozen_clock(FIXED_NOW)
        self._frozen_clock.__enter__()

    def tearDown(self):
        self._frozen_clock.__exit__(None, None, None)
        fixture.M2ServiceTest.tearDown(self)

    def state(self):
        status, data = self.request("GET", "/api/state?light=1")
        self.assertEqual(status, 200, data)
        return data

    def _daily(self):
        task = manual_task("t_daily_api", "每日任务",
                           deadline=point("2026-12-26T09:00:00+08:00"))
        task["recurrence"] = {"freq": "daily", "time": "09:00",
                              "precision": "datetime", "raw": "每天09:00"}
        self.seed([task])
        state = self.state()
        series = [t for t in state["tasks"] if (t.get("recurrence") or {}).get("series_id") == "t_daily_api"]
        self.assertEqual(len(series), 8)
        return series

    def test_series_route_pause_resume_end_restore_and_end_date(self):
        series = self._daily()
        ids = {task["id"] for task in series}
        status, payload = self.request(
            "POST", "/api/tasks/t_daily_api/series", {"action": "pause"})
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["task"]["recurrence"].get("paused"))
        state = self.state()
        paused = [t for t in state["tasks"] if t["id"] in ids]
        self.assertEqual(len(paused), 8)
        self.assertTrue(all(t["series_hidden"] for t in paused))
        self.assertEqual(sum(day["deadline_count"] for day in state["capacity"]), 0)
        self.assertEqual(sum(day["deadline_count"] for day in state["capacity_forecast"]), 0)
        status, _ = self.request(
            "POST", "/api/tasks/t_daily_api/series", {"action": "resume"})
        self.assertEqual(status, 200)
        state = self.state()
        self.assertEqual(len([t for t in state["tasks"] if t["id"] in ids]), 8)
        self.assertTrue(all(not t["series_hidden"] for t in state["tasks"] if t["id"] in ids))
        self.assertEqual(state["capacity"][0]["deadline_count"], 1)

        status, payload = self.request(
            "POST", "/api/tasks/t_daily_api/series", {"action": "end"})
        self.assertEqual(status, 200, payload)
        state = self.state()
        self.assertTrue(all(t["series_hidden"] for t in state["tasks"] if t["id"] in ids))
        status, _ = self.request(
            "POST", "/api/tasks/t_daily_api/series", {"action": "restore"})
        self.assertEqual(status, 200)
        state = self.state()
        self.assertFalse(any(t["series_hidden"] for t in state["tasks"] if t["id"] in ids))

        status, payload = self.request(
            "POST", "/api/tasks/t_daily_api/series",
            {"action": "set_end", "until": "2026-12-27"})
        self.assertEqual(status, 200, payload)
        state = self.state()
        hidden_anchors = sorted(
            t["recurrence"]["anchor_date"] for t in state["tasks"]
            if t["id"] in ids and t["series_hidden"]
        )
        self.assertEqual(hidden_anchors, ["2026-12-28", "2026-12-29", "2026-12-30",
                                          "2026-12-31", "2027-01-01", "2027-01-02"])
        self.assertEqual(state["capacity"][0]["deadline_count"], 1)
        self.assertEqual(state["capacity"][1]["deadline_count"], 1)
        status, _ = self.request(
            "POST", "/api/tasks/t_daily_api/series", {"action": "set_end", "until": None})
        self.assertEqual(status, 200)
        self.assertFalse(any(t["series_hidden"] for t in self.state()["tasks"] if t["id"] in ids))

        status, payload = self.request(
            "POST", "/api/tasks/t_daily_api/series", {"action": "set_end", "until": "bad"})
        self.assertEqual(status, 400)
        status, payload = self.request(
            "POST", "/api/tasks/t_daily_api/series", {"action": "nope"})
        self.assertEqual(status, 400)
        status, payload = self.request(
            "POST", "/api/tasks/missing/series", {"action": "pause"})
        self.assertEqual(status, 404)

    def test_skip_status_advances_weekly_and_reopen_removes_untouched_next(self):
        task = manual_task("t_weekly_api", "每周值班", status="event",
                           event_start=point("2026-12-30T20:00:00+08:00"))
        task["recurrence"] = {"freq": "weekly", "weekday": 3, "time": "20:00",
                              "precision": "datetime", "raw": "每周三 20:00"}
        self.seed([task])
        status, payload = self.request(
            "POST", "/api/tasks/t_weekly_api/status", {"status": "dismissed"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["task"]["user_status"], "dismissed")
        self.assertIsNotNone(payload["next_task"])
        next_id = payload["next_task"]["id"]
        self.assertEqual(payload["next_task"]["event_start"]["at"], "2027-01-06T20:00:00+08:00")
        status, payload = self.request(
            "POST", "/api/tasks/t_weekly_api/status", {"status": "open"})
        self.assertEqual(status, 200, payload)
        self.assertIsNone(self.store.get_task(next_id))
        self.assertNotIn("last_next_task_id", payload["task"]["recurrence"])

    def test_past_weekly_event_can_be_caught_up_from_state(self):
        task = manual_task("t_missed_api", "每周值班", status="event",
                           event_start=point("2026-12-23T20:00:00+08:00"))
        task["recurrence"] = {"freq": "weekly", "weekday": 3, "time": "20:00",
                              "precision": "datetime", "raw": "每周三 20:00",
                              "series_id": "t_missed_api"}
        self.seed([task])
        state = self.state()
        missed = next(t for t in state["tasks"] if t["id"] == "t_missed_api")
        self.assertEqual(missed["user_status"], "open")
        self.assertFalse(missed["series_hidden"])
        self.assertEqual(len([t for t in state["tasks"]
                              if (t.get("recurrence") or {}).get("series_id") == "t_missed_api"]), 1)
        status, payload = self.request(
            "POST", "/api/tasks/t_missed_api/status", {"status": "done"})
        self.assertEqual(status, 200, payload)
        self.assertIsNotNone(payload["next_task"])
        self.assertEqual(payload["next_task"]["event_start"]["at"], "2026-12-30T20:00:00+08:00")
        self.assertEqual(payload["task"]["completed_at"][:10], "2026-12-26")

    def test_paused_prep_series_marks_event_prep_link_hidden_and_restore_repoints_it(self):
        exam = manual_task("exam_link", "材料力学期末考试", status="event",
                           event_start=point("2027-01-05T23:59:59+08:00", precision="date"))
        self.seed([exam])
        status, result = self.request("POST", "/api/tasks/exam_link/prepare", {"template": "exam"})
        self.assertEqual(status, 200, result)
        prep_id = result["task_id"]
        prep = self.store.get_task(prep_id)
        self.store.edit_task(
            prep_id, title=prep["title"], action=prep["action"], steps=prep["steps"],
            deadline=None, event_start=None,
            recurrence={"freq": "daily", "time": None, "precision": "date", "raw": "每天",
                        "series_id": prep_id},
            uncertainties=prep["uncertainties"],
        )
        state = self.state()
        link = next(t for t in state["tasks"] if t["id"] == "exam_link")["prep_link"]
        self.assertFalse(link["series_hidden"])
        self.assertEqual(link["task_id"], prep_id)
        status, payload = self.request(
            "POST", f"/api/tasks/{prep_id}/series", {"action": "pause"})
        self.assertEqual(status, 200, payload)
        state = self.state()
        link = next(t for t in state["tasks"] if t["id"] == "exam_link")["prep_link"]
        self.assertTrue(link["series_hidden"])
        self.assertTrue(all(t["series_hidden"] for t in state["tasks"] if t.get("prep_for")))
        status, _ = self.request(
            "POST", f"/api/tasks/{prep_id}/series", {"action": "resume"})
        self.assertEqual(status, 200)
        state = self.state()
        link = next(t for t in state["tasks"] if t["id"] == "exam_link")["prep_link"]
        self.assertFalse(link["series_hidden"])
        self.assertEqual(link["task_id"], prep_id)


class TestSeriesRemindersAndInbox(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "reminders.sqlite3")
        task = _rec_task("t_remind", field="deadline", at="2026-12-30T20:00:00+08:00")
        task.update(status="must_do", ai_category="must_do")
        task["recurrence"]["series_id"] = "t_remind"
        self.store.save_manual_tasks([task])
        self.now = datetime(2026, 12, 30, 19, 30, tzinfo=SHANGHAI)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def _active(self, now):
        tasks = self.store.list_tasks()
        daily_instances.annotate_series_state(self.store, tasks, now=now)
        return [task for task in tasks if not task.get("series_hidden")]

    def test_due_reminders_pause_end_resume_restore(self):
        self.assertEqual(len(reminders.due_reminders(self._active(self.now), self.now)), 1)
        self.store.set_series_paused("t_remind", True, at="2026-12-30T19:31:00+08:00")
        self.assertEqual(reminders.due_reminders(self._active(self.now), self.now), [])
        self.store.set_series_paused("t_remind", False, at="2026-12-30T19:32:00+08:00")
        self.assertEqual(len(reminders.due_reminders(self._active(self.now), self.now)), 1)
        self.store.set_series_ended("t_remind", True, at="2026-12-30T19:33:00+08:00")
        self.assertEqual(reminders.due_reminders(self._active(self.now), self.now), [])
        self.store.set_series_ended("t_remind", False, at="2026-12-30T19:34:00+08:00")
        self.assertEqual(len(reminders.due_reminders(self._active(self.now), self.now)), 1)

    def test_worker_tick_does_not_notify_paused_or_ended_series(self):
        calls = []
        clock = {"now": self.now}
        worker = ReminderWorker(
            self.store,
            notifier=lambda title, body: calls.append((title, body)) or True,
            now_fn=lambda: clock["now"],
        )

        def tick_at(stamp):
            clock["now"] = stamp
            return worker.tick()

        def clear_sent():
            with self.store._write_scope():
                self.store.conn.execute("DELETE FROM app_meta WHERE key LIKE 'reminder_sent:%'")

        self.assertEqual(len(tick_at(self.now)), 1)
        self.assertEqual(len(calls), 1)
        self.store.set_series_paused("t_remind", True, at="2026-12-30T19:31:00+08:00")
        clear_sent()
        self.assertEqual(tick_at(datetime(2026, 12, 30, 19, 35, tzinfo=SHANGHAI)), [])
        self.assertEqual(len(calls), 1)
        self.store.set_series_paused("t_remind", False, at="2026-12-30T19:36:00+08:00")
        self.assertEqual(len(tick_at(datetime(2026, 12, 30, 19, 37, tzinfo=SHANGHAI))), 1)
        self.assertEqual(len(calls), 2)
        self.store.set_series_ended("t_remind", True, at="2026-12-30T19:38:00+08:00")
        clear_sent()
        self.assertEqual(tick_at(datetime(2026, 12, 30, 19, 39, tzinfo=SHANGHAI)), [])
        self.assertEqual(len(calls), 2)
        self.store.set_series_ended("t_remind", False, at="2026-12-30T19:40:00+08:00")
        self.assertEqual(len(tick_at(datetime(2026, 12, 30, 19, 41, tzinfo=SHANGHAI))), 1)
        self.assertEqual(len(calls), 3)

    def test_evening_digest_skips_paused_series_and_includes_it_after_resume(self):
        digest_task = _rec_task("t_digest", field="deadline", at="2026-12-31T11:00:00+08:00")
        digest_task.update(status="must_do", ai_category="must_do")
        digest_task["recurrence"]["series_id"] = "t_digest"
        digest_task["recurrence"]["weekday"] = 4
        self.store.save_manual_tasks([digest_task])
        now = datetime(2026, 12, 30, 22, 35, tzinfo=SHANGHAI)
        last = now - timedelta(minutes=20)
        tasks = self._active(now)
        summary = reminders.digest(tasks, now, last, set())
        self.assertIsNotNone(summary)
        # The digest text uses the task title (the shared fixture's "值班").
        self.assertIn("值班", summary[1])
        self.store.set_series_paused("t_digest", True, at="2026-12-30T22:36:00+08:00")
        self.assertIsNone(reminders.digest(self._active(now), now, last, set()))
        self.store.set_series_paused("t_digest", False, at="2026-12-30T22:37:00+08:00")
        self.assertIsNotNone(reminders.digest(self._active(now), now, last, set()))

    def test_inbox_marks_reminder_for_paused_series_as_handled_and_restores_it(self):
        journal.push(self.store, "事项提醒", "值班 · 1 小时内截止",
                     True, [["t_remind", "2026-12-30T20:00:00+08:00"]])
        full = self.store.list_tasks()
        daily_instances.annotate_series_state(self.store, full, now=self.now)
        self.assertEqual(journal.inbox(self.store, full, self.now)[0]["status"], "未查看")
        self.store.set_series_paused("t_remind", True, at="2026-12-30T19:31:00+08:00")
        full = self.store.list_tasks()
        daily_instances.annotate_series_state(self.store, full, now=self.now)
        self.assertEqual(journal.inbox(self.store, full, self.now)[0]["status"], "已处理")
        self.store.set_series_paused("t_remind", False, at="2026-12-30T19:32:00+08:00")
        full = self.store.list_tasks()
        daily_instances.annotate_series_state(self.store, full, now=self.now)
        self.assertEqual(journal.inbox(self.store, full, self.now)[0]["status"], "未查看")


class TestPlannerExcludesPausedSeries(unittest.TestCase):
    def test_paused_and_ended_series_leave_planner_context_and_return_on_resume(self):
        import json
        from notice_app.planner.service import context_for_store
        from tests.test_planner_api import FIXED_NOW

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "planner-series.sqlite3")
            try:
                task = manual_task(
                    "w", "周会", status="event",
                    event_start=point("2026-12-30T20:00:00+08:00"),
                )
                task["recurrence"] = {
                    "freq": "weekly", "weekday": 3, "time": "20:00",
                    "precision": "datetime", "raw": "每周三 20:00",
                }
                store.save_manual_tasks([task])
                now = int(FIXED_NOW.timestamp() // 60)

                def visible():
                    ctx = context_for_store(store, now=now, days=7)
                    return "周会" in json.dumps(ctx, ensure_ascii=False)

                self.assertTrue(visible())
                store.set_series_paused("w", True)
                self.assertFalse(visible())
                store.set_series_paused("w", False)
                self.assertTrue(visible())
                store.set_series_ended("w", True)
                self.assertFalse(visible())
                store.set_series_ended("w", False)
                self.assertTrue(visible())
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
