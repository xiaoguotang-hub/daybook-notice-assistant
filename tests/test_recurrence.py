from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from notice_app.recurrence import (
    advance_timepoint,
    first_occurrence_date,
    format_recurrence,
    next_occurrence,
    normalize_recurrence,
)
from notice_app import daily_instances
from notice_app.store import SHANGHAI, Store


def _rule(**overrides):
    base = {"freq": "weekly", "weekday": 3, "time": "20:00", "precision": "datetime", "raw": "每周三 20:00"}
    base.update(overrides)
    return base


def _rec_task(task_id, *, field="event_start", at="2026-12-30T20:00:00+08:00", rule=None):
    point = {"raw": "每周三 20:00", "at": at, "precision": "datetime"}
    return {
        "id": task_id,
        "status": "event",
        "ai_category": "event",
        "title": "值班",
        "action": "每周三 20:00 值班",
        "steps": [],
        "deadline": point if field == "deadline" else None,
        "event_start": point if field == "event_start" else None,
        "relevance_reason": "用户手动录入",
        "confidence": 0.95,
        "review_flags": [],
        "uncertainties": [],
        "evidence": [],
        "recurrence": rule or _rule(),
    }


class TestRecurrenceArithmetic(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "state.sqlite3")

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_weekly_and_daily_advance_to_next_future(self):
        now = datetime(2026, 12, 24, 21, 30, tzinfo=SHANGHAI)
        anchor = datetime(2026, 12, 30, 20, 0, tzinfo=SHANGHAI)
        self.assertEqual(next_occurrence(_rule(), anchor, now), datetime(2027, 1, 6, 20, 0, tzinfo=SHANGHAI))
        daily = {"freq": "daily", "time": "09:00", "precision": "datetime", "raw": "每天09:00"}
        overdue = datetime(2026, 12, 24, 9, 0, tzinfo=SHANGHAI)
        self.assertEqual(next_occurrence(daily, overdue, now), datetime(2026, 12, 25, 9, 0, tzinfo=SHANGHAI))

    def test_monthly_date_only_and_month_end_clamp(self):
        now = datetime(2027, 1, 10, 10, 0, tzinfo=SHANGHAI)
        rule = {"freq": "monthly", "day": 15, "time": None, "precision": "date", "raw": "每月15号"}
        anchor = datetime(2027, 1, 15, 23, 59, 59, tzinfo=SHANGHAI)
        self.assertEqual(next_occurrence(rule, anchor, now), datetime(2027, 2, 15, 23, 59, 59, tzinfo=SHANGHAI))
        # Completing a January occurrence very late skips past months.
        late_now = datetime(2027, 3, 2, 10, 0, tzinfo=SHANGHAI)
        self.assertEqual(next_occurrence(rule, anchor, late_now), datetime(2027, 3, 15, 23, 59, 59, tzinfo=SHANGHAI))
        end_rule = {"freq": "monthly", "day": 31, "time": "18:00", "precision": "datetime", "raw": "每月31号"}
        jan = datetime(2027, 1, 31, 18, 0, tzinfo=SHANGHAI)
        self.assertEqual(next_occurrence(end_rule, jan, now), datetime(2027, 2, 28, 18, 0, tzinfo=SHANGHAI))

    def test_normalize_and_format(self):
        rule = normalize_recurrence({"freq": "WEEKLY", "weekday": "周三", "time": "20：00", "raw": "每周三 20:00"})
        self.assertEqual(rule["weekday"], 3)
        self.assertEqual(rule["time"], "20:00")
        self.assertEqual(format_recurrence(rule), "每周三 20:00")
        self.assertEqual(format_recurrence(normalize_recurrence({"freq": "monthly", "day": 15})), "每月15日")
        self.assertIsNone(normalize_recurrence({"freq": "weekly", "weekday": 9}))
        self.assertEqual(normalize_recurrence({"freq": "daily", "series_id": "t_base"})["series_id"], "t_base")

    def test_advance_timepoint_keeps_precision_and_updates_at(self):
        point = {"raw": "每周三 20:00", "at": "2026-12-30T20:00:00+08:00", "precision": "datetime"}
        now = datetime(2026, 12, 30, 21, 0, tzinfo=SHANGHAI)
        nxt = advance_timepoint(point, _rule(), now)
        self.assertEqual(nxt["at"], "2027-01-06T20:00:00+08:00")
        self.assertEqual(nxt["precision"], "datetime")

    def test_anchor_date_normalization_and_first_occurrence_date(self):
        anchored = normalize_recurrence({"freq": "daily", "anchor_date": "2026-12-27"})
        self.assertEqual(anchored["anchor_date"], "2026-12-27")
        self.assertTrue(normalize_recurrence({"freq": "daily", "independent": True}).get("independent"))
        self.assertNotIn("anchor_date", normalize_recurrence({"freq": "daily", "anchor_date": "bad"}))
        self.assertEqual(first_occurrence_date({"freq": "daily"}, date(2026, 12, 26)), date(2026, 12, 26))
        self.assertEqual(first_occurrence_date({"freq": "weekly", "weekday": 1}, date(2026, 12, 26)), date(2026, 12, 28))
        self.assertEqual(first_occurrence_date({"freq": "weekly", "weekday": 6}, date(2026, 12, 26)), date(2026, 12, 26))
        self.assertEqual(first_occurrence_date({"freq": "monthly", "day": 15}, date(2026, 12, 20)), date(2027, 1, 15))
        self.assertEqual(first_occurrence_date({"freq": "monthly", "day": 31}, date(2027, 2, 10)), date(2027, 2, 28))

    def test_independent_daily_occurrence_completes_without_a_next_task(self):
        rule = {"freq": "daily", "time": None, "precision": "date", "raw": "每天", "series_id": "t_floating", "anchor_date": "2026-12-26", "independent": True}
        task = _rec_task("t_floating", field="deadline", rule=rule)
        task.update(deadline=None, event_start=None, status="must_do", ai_category="must_do")
        self.store.save_manual_tasks([task])
        result = self.store.complete_task("t_floating", at="2026-12-26T20:00:00+08:00")
        self.assertIsNone(result["next_task"])
        self.assertEqual(result["task"]["user_status"], "done")
        self.assertEqual(result["task"]["recurrence"]["anchor_date"], "2026-12-26")
        self.assertNotIn("last_next_task_id", result["task"]["recurrence"])
        reopened = self.store.set_user_status("t_floating", "open")
        self.assertEqual(reopened["user_status"], "open")
        self.assertEqual(reopened["recurrence"]["anchor_date"], "2026-12-26")
        self.assertEqual(reopened["recurrence"]["independent"], True)

    def test_ensure_daily_occurrences_expands_window_and_is_idempotent(self):
        task = _rec_task("t_daily_float", field="deadline", rule={
            "freq": "daily", "time": None, "precision": "date", "raw": "每天",
            "series_id": "t_daily_float",
        })
        task.update(deadline=None, event_start=None, status="must_do", ai_category="must_do")
        self.store.save_manual_tasks([task])
        now = datetime(2026, 12, 26, 20, 0, tzinfo=SHANGHAI)
        created = daily_instances.ensure_daily_occurrences(self.store, now=now)
        self.assertEqual(len(created), 7)
        occurrences = self.store.list_tasks()
        self.assertEqual(len(occurrences), 8)
        anchors = sorted((t["recurrence"].get("anchor_date") for t in occurrences))
        self.assertEqual(anchors, [f"2026-12-{d:02d}" for d in range(26, 32)] + ["2027-01-01", "2027-01-02"])
        self.assertTrue(all(t["recurrence"].get("independent") is True for t in occurrences))
        self.assertTrue(all(t["deadline"] is None and t["event_start"] is None for t in occurrences))
        self.assertEqual(daily_instances.ensure_daily_occurrences(self.store, now=now), [])

        # Completing one day's occurrence is local: no next task, other days remain.
        done = self.store.complete_task("t_daily_float", at="2026-12-26T20:05:00+08:00")
        self.assertIsNone(done["next_task"])
        self.assertEqual(len(self.store.list_tasks()), 8)
        opened = [t for t in self.store.list_tasks() if t["user_status"] == "open"]
        self.assertEqual(len(opened), 7)
        self.assertTrue(all(t["id"] != "t_daily_float" for t in opened))

        # The rolling window tops up by exactly one on the next day.
        tomorrow = daily_instances.ensure_daily_occurrences(self.store, now=now + timedelta(days=1))
        self.assertEqual(len(tomorrow), 1)
        self.assertEqual(len(self.store.list_tasks()), 9)
        self.assertIn("2027-01-03", [t["recurrence"].get("anchor_date") for t in self.store.list_tasks()])
        self.assertEqual(daily_instances.ensure_daily_occurrences(self.store, now=now + timedelta(days=1)), [])

    def test_timed_daily_occurrences_shift_the_time_to_each_own_day(self):
        rule = {
            "freq": "daily", "time": "20:00", "precision": "datetime",
            "raw": "每天 20:00", "series_id": "t_daily_timed",
        }
        task = _rec_task(
            "t_daily_timed", field="event_start",
            at="2026-12-26T20:00:00+08:00", rule=rule,
        )
        self.store.save_manual_tasks([task])
        now = datetime(2026, 12, 26, 18, 0, tzinfo=SHANGHAI)
        self.assertEqual(len(daily_instances.ensure_daily_occurrences(self.store, now=now)), 7)
        all_tasks = self.store.list_tasks()
        self.assertEqual(len(all_tasks), 8)
        for copy in all_tasks:
            anchor = copy["recurrence"]["anchor_date"]
            self.assertTrue(copy["recurrence"].get("independent"))
            self.assertEqual(copy["event_start"]["at"], f"{anchor}T20:00:00+08:00")
            self.assertIsNone(copy["deadline"])
        self.assertEqual(len(daily_instances.ensure_daily_occurrences(self.store, now=now)), 0)
        done = self.store.complete_task("t_daily_timed", at="2026-12-26T20:15:00+08:00")
        self.assertIsNone(done["next_task"])
        self.assertEqual(len(self.store.list_tasks()), 8)


class TestRecurringStoreFlow(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "state.sqlite3")

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_complete_creates_next_weekly_and_undo_removes_untouched_next(self):
        self.store.save_manual_tasks([_rec_task("t_weekly_rec")])
        result = self.store.complete_task("t_weekly_rec", at="2026-12-30T21:00:00+08:00")
        self.assertEqual(result["task"]["user_status"], "done")
        nxt = result["next_task"]
        self.assertIsNotNone(nxt)
        self.assertEqual(nxt["event_start"]["at"], "2027-01-06T20:00:00+08:00")
        self.assertEqual(nxt["recurrence"]["series_id"], "t_weekly_rec")
        self.assertEqual(nxt["user_status"], "open")
        self.assertEqual(nxt["title"], "值班")
        self.assertEqual(result["task"]["recurrence"]["last_next_task_id"], nxt["id"])
        self.assertIn("recurrence_next", [e["kind"] for e in self.store.task_history("t_weekly_rec")])
        self.assertIn("recurrence_created", [e["kind"] for e in self.store.task_history(nxt["id"])])

        reopened = self.store.set_user_status("t_weekly_rec", "open")
        self.assertEqual(reopened["user_status"], "open")
        self.assertIsNone(self.store.get_task(nxt["id"]))
        self.assertNotIn("last_next_task_id", reopened["recurrence"])

    def test_complete_monthly_date_only_advances_and_survives_sync_style_upsert(self):
        rule = {"freq": "monthly", "day": 15, "time": None, "precision": "date", "raw": "每月15号"}
        task = _rec_task(
            "t_monthly_rec", field="deadline", at="2027-01-15T23:59:59+08:00",
            rule=rule,
        )
        task["status"] = "must_do"
        task["ai_category"] = "must_do"
        task["deadline"]["precision"] = "date"
        task["deadline"]["raw"] = "每月15号"
        self.store.save_manual_tasks([task])
        # A normal sync re-analysis of the same task (recurrence=None) must not erase the rule.
        self.store.save_manual_tasks([{**task, "recurrence": None}])
        self.assertIsNotNone(self.store.get_task("t_monthly_rec")["recurrence"])
        result = self.store.complete_task("t_monthly_rec", at="2027-01-10T10:00:00+08:00")
        nxt = result["next_task"]
        self.assertEqual(nxt["deadline"]["at"], "2027-02-15T23:59:59+08:00")
        self.assertEqual(nxt["deadline"]["precision"], "date")

    def test_edit_task_records_changes_and_history(self):
        self.store.save_manual_tasks([_rec_task("t_edit_task")])
        old = self.store.get_task("t_edit_task")
        new_deadline = {"raw": "改到周五下午", "at": "2026-12-25T23:59:59+08:00", "precision": "date", "manual": True}
        updated = self.store.edit_task(
            "t_edit_task", title="新的标题", action="新的动作", steps=["第一步", "第二步"],
            deadline=new_deadline, event_start=None, recurrence=None,
        )
        self.assertEqual(updated["title"], "新的标题")
        self.assertEqual(updated["steps"], ["第一步", "第二步"])
        self.assertEqual(updated["deadline"]["at"], new_deadline["at"])
        self.assertIsNone(updated["recurrence"])
        # Editing only changes what was edited; confirmation is its own action.
        self.assertFalse(updated["review_confirmed"])
        history = self.store.task_history("t_edit_task")
        self.assertEqual(history[0]["kind"], "user_edit")
        changes = history[0]["detail"]["changes"]
        self.assertEqual(changes["title"], [old["title"], "新的标题"])
        self.assertIn("deadline", changes)
        self.assertIn("recurrence", changes)


if __name__ == "__main__":
    unittest.main()
