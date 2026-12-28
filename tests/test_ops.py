from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from notice_app.backup import create_backup, list_backups
from notice_app.reminders import due_reminders, is_quiet_time
from notice_app.store import SHANGHAI, Store

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=SHANGHAI)


def _task(task_id, minutes_from_now, **overrides):
    due = NOW + timedelta(minutes=minutes_from_now)
    task = {
        "id": task_id,
        "title": "交报告",
        "user_status": "open",
        "ai_status": "must_do",
        "review_confirmed": False,
        "deadline": {"at": due.isoformat(), "raw": "测试", "precision": "datetime"},
        "snoozed_until": None,
    }
    task.update(overrides)
    return task


class TestReminderCandidates(unittest.TestCase):
    def test_one_hour_and_day_slots(self):
        items = due_reminders([
            _task("soon", 30),
            _task("today", 600),
            _task("later", 60 * 30),
        ], NOW, set())
        slots = {item["task_id"]: item["slot"] for item in items}
        self.assertEqual(slots, {"soon": "1h", "today": "24h"})
        self.assertIn("1 小时内", next(item["message"] for item in items if item["task_id"] == "soon"))

    def test_quiet_hours_snooze_review_and_sent_dedupe(self):
        self.assertTrue(is_quiet_time(NOW.replace(hour=23)))
        self.assertTrue(is_quiet_time(NOW.replace(hour=3)))
        self.assertFalse(is_quiet_time(NOW))
        self.assertEqual(due_reminders([_task("a", 30)], NOW.replace(hour=23), set()), [])
        self.assertEqual(due_reminders([_task("a", 30, snoozed_until=(NOW + timedelta(hours=1)).isoformat())], NOW, set()), [])
        self.assertEqual(due_reminders([_task("a", 30, ai_status="needs_review", review_confirmed=False)], NOW, set()), [])
        confirmed = due_reminders([_task("a", 30, ai_status="needs_review", review_confirmed=True)], NOW, set())
        self.assertEqual(len(confirmed), 1)
        key = confirmed[0]["key"]
        self.assertEqual(due_reminders([_task("a", 30)], NOW, {key}), [])


class TestStoreSafety(unittest.TestCase):
    def test_single_instance_lock_is_released_on_close(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.sqlite3"
            first = Store(path)
            with self.assertRaises(RuntimeError):
                Store(path)
            first.close()
            second = Store(path)
            second.close()

    def test_backup_and_restore_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.sqlite3"
            store = Store(path)
            try:
                store.set_meta("marker", "before")
                target = create_backup(path)
                listed = list_backups(path)
                self.assertTrue(listed)
                self.assertEqual(listed[0]["name"], target.name)
                self.assertTrue(listed[0]["restorable"])
                store.set_meta("marker", "after")
                store.restore_from_backup(target)
                self.assertEqual(store.get_meta("marker"), "before")
                self.assertEqual(store.get_meta("schema_version"), "2")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
