"""Regressions for #06: long summaries must not swallow items or individual reminders."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

from notice_app import reminders
from notice_app.reminders import ReminderWorker, digest_batches, due_reminders
from notice_app.store import SHANGHAI, Store
from tests.test_store import _task


NOW = datetime(2026, 12, 26, 22, 30, tzinfo=SHANGHAI)
BODY_LIMIT = reminders.BALLOON_TEXT_LIMIT


def make_tasks(count, *, minutes, prefix="通知事项", title_length=0):
    tasks = []
    for index in range(count):
        title = f"{prefix}{index + 1}"
        if title_length:
            title += "".join(chr(0x4E00 + (index * 13 + j) % 500) for j in range(title_length))
        at = NOW + timedelta(minutes=minutes)
        tasks.append(_task(f"d{index}", title=title, due=at.isoformat(), due_raw=f"12月26日{at:%H:%M}",
                           user_status="open", ai_status="must_do"))
    return tasks


def make_events(count, *, minutes, prefix="通知事项", title_length=0):
    tasks = []
    for index in range(count):
        title = f"{prefix}{index + 1}"
        if title_length:
            title += "".join(chr(0x4E00 + (index * 13 + j) % 500) for j in range(title_length))
        at = NOW + timedelta(minutes=minutes)
        tasks.append(_task(f"e{index}", title=title, deadline=None,
                           event_start={"at": at.isoformat(), "raw": f"12月26日{at:%H:%M}", "precision": "datetime"},
                           status="event", ai_status="event", user_status="open"))
    return tasks


class DigestBatchUnit(unittest.TestCase):
    def test_batches_complete_items_and_keep_near_deadline_reminders(self):
        tasks = make_tasks(6, minutes=45, title_length=24)
        batches = digest_batches(tasks, NOW, NOW, set())
        self.assertGreaterEqual(len(batches), 2)
        lines = []
        for batch in batches:
            self.assertLessEqual(len(batch["text"]), BODY_LIMIT)
            self.assertTrue(batch["text"])
            for key in batch["covered"]:
                self.assertFalse(key.endswith(":1h"), key)
            lines.extend(batch["text"].splitlines())
        self.assertEqual(len(lines), 6)
        for task in tasks:
            self.assertEqual(sum(task["title"] in line for line in lines), 1, task["title"])
            self.assertEqual(sum(line.startswith("12/26 23:15 ") for line in lines if task["title"] in line), 1)
        self.assertTrue(all(len(line) <= BODY_LIMIT for line in lines))
        covered = set().union(*(batch["covered"] for batch in batches))
        due = due_reminders(tasks, NOW, covered)
        self.assertEqual({item["task_id"] for item in due}, {task["id"] for task in tasks})
        self.assertEqual({item["slot"] for item in due}, {"1h"})
        self.assertIn(":24h", ":".join(covered))

    def test_oversized_single_item_keeps_title_time_and_view_entry(self):
        title = "超长标题" + "很长的事项说明" * 60
        task = _task("long", title=title, due=(NOW + timedelta(minutes=45)).isoformat(), due_raw="12月26日23:15",
                     user_status="open", ai_status="must_do")
        batches = digest_batches([task], NOW, NOW, set())
        self.assertEqual(len(batches), 1)
        line, = batches[0]["text"].splitlines()
        self.assertLessEqual(len(line), BODY_LIMIT)
        self.assertTrue(line.startswith("12/26 23:15 "))
        self.assertIn("超长标题", line)
        self.assertIn("查看", line)
        self.assertIn("通知助手", line)
        self.assertLessEqual(len(batches[0]["covered"]), 3)

    def test_near_event_keeps_its_independent_30_minute_reminder(self):
        at = NOW + timedelta(minutes=20)
        task = _task("near-event", title="上课", deadline=None,
                     event_start={"at": at.isoformat(), "raw": "12月26日22:50", "precision": "datetime"},
                     status="event", ai_status="event", user_status="open")
        batches = digest_batches([task], NOW, NOW, set())
        self.assertEqual(len(batches), 1)
        self.assertIn("上课", batches[0]["text"])
        covered = batches[0]["covered"]
        self.assertFalse(any(key.endswith(":event30") for key in covered))
        self.assertTrue(any(key.endswith(":event120") for key in covered))
        due = due_reminders([task], NOW, covered)
        self.assertEqual([(item["task_id"], item["slot"]) for item in due], [("near-event", "event30")])

    def test_offscreen_missed_batches_keep_urgent_standalone_reminder(self):
        now = datetime(2026, 12, 26, 15, 0, tzinfo=SHANGHAI)
        last = now - timedelta(hours=2)
        tasks = make_tasks(6, minutes=30, title_length=24)
        for task in tasks:
            task["deadline"]["at"] = (now + timedelta(minutes=30)).isoformat()
        batches = digest_batches(tasks, now, last, set())
        self.assertGreaterEqual(len(batches), 2)
        self.assertTrue(all("离线及免打扰期间" in batch["title"] for batch in batches))
        lines = [line for batch in batches for line in batch["text"].splitlines()]
        self.assertEqual(len(lines), 6)
        self.assertTrue(all(len(batch["text"]) <= BODY_LIMIT for batch in batches))
        covered = set().union(*(batch["covered"] for batch in batches))
        self.assertFalse(any(key.endswith(":1h") for key in covered))
        due = due_reminders(tasks, now, covered)
        self.assertEqual(len(due), 6)
        self.assertEqual({item["slot"] for item in due}, {"1h"})


class DigestWorker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Store(Path(tmp.name) / "reminders.db")
        self.addCleanup(self.db.close)

    def worker(self, sender, now=NOW, **kwargs):
        return ReminderWorker(self.db, notifier=sender, now_fn=lambda: now, **kwargs)

    def test_saved_schedule_changes_worker_without_restart_and_keeps_slot_keys(self):
        import json
        from dataclasses import asdict
        self.db.save_manual_tasks(make_tasks(1, minutes=85))
        sender = Mock(return_value=True)
        worker = self.worker(sender)
        rule = asdict(reminders.ReminderSchedule(deadline_minutes=(80, 5), digest_enabled=False))
        self.db.set_meta("reminder_schedule", json.dumps(rule))
        self.assertEqual(worker.tick(), [])
        rule["deadline_minutes"] = [90, 5]
        self.db.set_meta("reminder_schedule", json.dumps(rule))
        self.assertIn("90 分钟内截止", worker.tick()[0]["message"])
        rule["deadline_minutes"] = [120, 5]
        self.db.set_meta("reminder_schedule", json.dumps(rule))
        self.assertEqual(worker.tick(), [])
        self.assertEqual(sender.call_count, 1)

    def test_quiet_boundaries_and_custom_event_and_plan(self):
        rule = reminders.ReminderSchedule(quiet_start="12:30", quiet_end="13:45", plan_minutes=100,
                                           event_minutes=(50, 15))
        self.assertTrue(reminders.is_quiet_time(NOW.replace(hour=12,minute=30), rule))
        self.assertFalse(reminders.is_quiet_time(NOW.replace(hour=13,minute=45), rule))
        self.assertFalse(reminders.is_quiet_time(NOW.replace(hour=0), rule))
        task = make_events(1, minutes=10)[0]
        task["plan"] = {"at": (NOW+timedelta(minutes=95)).isoformat()}
        alerts = due_reminders([task], NOW, schedule=rule)
        self.assertEqual([x["slot"] for x in alerts], ["event30","plan"])
        self.assertIn("15 分钟", alerts[0]["message"])
        self.assertIn("100 分钟", alerts[1]["message"])
        self.assertFalse(due_reminders(make_events(1, minutes=51), NOW, schedule=rule))

    def test_custom_digest_crosses_midnight_once_and_respects_horizon(self):
        rule = reminders.ReminderSchedule(quiet_enabled=False, digest_time="23:50", digest_until="08:15")
        tasks = make_tasks(1, minutes=180) + make_events(1, minutes=600)
        start = NOW.replace(hour=23,minute=50)
        self.assertFalse(digest_batches(tasks, start-timedelta(minutes=1), None, schedule=rule))
        batch = digest_batches(tasks, start, None, schedule=rule)[0]
        self.assertEqual(len(batch["refs"]),1)
        self.assertTrue(batch["title"].startswith("每日汇总"))
        after = start+timedelta(minutes=15)
        self.assertFalse(digest_batches(tasks, after, None, batch["covered"], schedule=rule))
        self.assertTrue(digest_batches(tasks, after, None, schedule=rule))
        self.assertFalse(digest_batches(tasks, start+timedelta(minutes=30), None, schedule=rule))

    def test_offline_uses_configured_lead_and_gap(self):
        rule = reminders.ReminderSchedule(deadline_minutes=(80, 10), digest_enabled=False, offline_minutes=20)
        tasks = make_tasks(1, minutes=75)
        self.assertFalse(digest_batches(tasks, NOW, NOW-timedelta(minutes=10), schedule=rule))
        batch = digest_batches(tasks, NOW, NOW-timedelta(minutes=21), schedule=rule)[0]
        self.assertTrue(any(k.endswith(":24h") for k in batch["covered"]))

    def test_evening_digest_sends_every_batch_once_and_records_only_delivered(self):
        tasks = make_tasks(6, minutes=180, title_length=24)
        self.db.save_manual_tasks(tasks)
        expected = digest_batches(tasks, NOW, None, set())
        self.assertGreaterEqual(len(expected), 2)
        sender = Mock(return_value=True)
        worker = self.worker(sender)
        worker.tick()
        self.assertEqual(sender.call_count, len(expected))
        posted = [call.args[1] for call in sender.call_args_list]
        self.assertTrue(all(len(text) <= BODY_LIMIT for text in posted))
        self.assertEqual(sorted(line for text in posted for line in text.splitlines()),
                         sorted(line for batch in expected for line in batch["text"].splitlines()))
        self.assertTrue(all(call.args[0].startswith("今晚与明早") for call in sender.call_args_list))
        keys = self.db.reminder_sent_keys()
        for batch in expected:
            self.assertTrue(batch["covered"] <= keys)
        self.assertEqual(worker.digest_attempt, 0)
        # A second tick does not repeat a delivered summary.
        worker.tick()
        self.assertEqual(sender.call_count, len(expected))
        local = self.db.get_meta("local_box") or "[]"
        self.assertEqual(local.count('"ok": true'), len(expected))

    def test_second_batch_failure_retries_only_unsent_batches(self):
        tasks = make_events(6, minutes=180, title_length=24)
        self.db.save_manual_tasks(tasks)
        expected = digest_batches(self.db.list_tasks(), NOW, None, set())
        self.assertGreaterEqual(len(expected), 2)
        sender = Mock(side_effect=[True, False] + [True] * 10)
        worker = self.worker(sender)
        worker.tick()
        self.assertEqual(sender.call_count, 2)
        first = expected[0]["covered"]
        keys = self.db.reminder_sent_keys()
        self.assertTrue(first <= keys)
        for batch in expected[1:]:
            self.assertFalse(batch["covered"] & keys)
        self.assertTrue(worker.digest_attempt >= 1)
        self.assertIsNone(self.db.get_meta("reminder_tick"))
        self.assertIn("今晚与明早", self.db.get_meta("last_digest") or "")
        first_lines = set(expected[0]["text"].splitlines())
        self.assertTrue(first_lines <= set((self.db.get_meta("last_digest") or "").splitlines()))

        worker.digest_retry = 0
        worker.tick()
        remaining = expected[1:]
        self.assertEqual(sender.call_count, 2 + len(remaining))
        posted_after = [call.args[1] for call in sender.call_args_list[2:]]
        self.assertTrue(all(len(text) <= BODY_LIMIT for text in posted_after))
        self.assertEqual(sorted(line for text in posted_after for line in text.splitlines()),
                         sorted(line for batch in remaining for line in batch["text"].splitlines()))
        self.assertFalse(any(line in first_lines for text in posted_after for line in text.splitlines()))
        keys = self.db.reminder_sent_keys()
        for batch in expected:
            self.assertTrue(batch["covered"] <= keys)
        self.assertEqual(worker.digest_attempt, 0)
        worker.tick()
        self.assertEqual(sender.call_count, 2 + len(remaining))

    def test_offline_digest_then_near_deadline_reminders_are_sent_once(self):
        now = datetime(2026, 12, 26, 15, 0, tzinfo=SHANGHAI)
        self.db.set_meta("reminder_tick", (now - timedelta(hours=2)).isoformat())
        tasks = make_tasks(6, minutes=30, title_length=24)
        for task in tasks:
            task["deadline"]["at"] = (now + timedelta(minutes=30)).isoformat()
        self.db.save_manual_tasks(tasks)
        expected = digest_batches(tasks, now, now - timedelta(hours=2), set())
        self.assertGreaterEqual(len(expected), 2)
        sender = Mock(return_value=True)
        worker = self.worker(sender, now=now)
        sent = worker.tick()
        digest_calls = [call for call in sender.call_args_list if str(call.args[0]).startswith("离线及免打扰期间")]
        reminder_calls = [call for call in sender.call_args_list if call.args[0] == "通知助手 · 事项提醒"]
        self.assertEqual(len(digest_calls), len(expected))
        self.assertEqual(len(reminder_calls), 6)
        self.assertEqual({item["slot"] for item in sent}, {"1h"})
        self.assertTrue(all(len(call.args[1]) <= BODY_LIMIT for call in digest_calls))
        lines = sorted(line for call in digest_calls for line in call.args[1].splitlines())
        self.assertEqual(len(lines), 6)
        count = sender.call_count
        worker.tick()
        self.assertEqual(sender.call_count, count)
        self.assertTrue(all(f":{'1h'}" in key for key in self.db.reminder_sent_keys()
                            if key.endswith(":1h")))
        self.assertEqual(len([key for key in self.db.reminder_sent_keys() if key.endswith(":1h")]), 6)


if __name__ == "__main__":
    unittest.main()
