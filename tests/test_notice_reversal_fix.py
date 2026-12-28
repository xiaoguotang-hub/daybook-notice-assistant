"""Regressions for #02: withdrawing an applied delay must not lose the task time."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from notice_app.notice_changes import classify, inbox, resolve
from notice_app.store import Store, now_iso
from tests.helpers import make_message
from tests.test_store import _task


ORIGINAL_AT = "2026-12-26T17:00:00+08:00"
LATER_AT = "2026-12-27T12:00:00+08:00"
DELAY_TEXT = "提交申请表延期到12月27日12:00"
REVERSAL_TEXT = "提交申请表不延期，仍按26日17:00交"


class NoticeReversalFix(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = Store(Path(tmp.name) / "changes.db")
        self.addCleanup(self.s.close)
        self.sid = self.s.add_source(
            source="wechat", account_id="a", conversation_id="room1", conversation_name="示例通知群"
        )
        initial = _task()
        self.s.commit_success(source_id=self.sid, until=1, analyzed_message_ids=[], tasks=[initial])

    def candidate(self, text, mid, ts, due, raw):
        task = _task("new", due=due, due_raw=raw)
        task["evidence"][0].update(quote=text, message_id=mid, timestamp=ts)
        return task

    def follow(self, text, mid, ts, candidate=None):
        self.s.ingest_messages(self.sid, [make_message(text, id=mid, ts_local=ts)])
        self.s.commit_success(
            source_id=self.sid, until=2, analyzed_message_ids=[mid], tasks=[candidate] if candidate else []
        )

    def replay(self, mid, candidate=None):
        self.s.commit_success(
            source_id=self.sid, until=2, analyzed_message_ids=[mid], tasks=[candidate] if candidate else []
        )

    def delay(self):
        self.follow(
            DELAY_TEXT,
            "m2",
            "2026-12-25T10:00:00+08:00",
            self.candidate(DELAY_TEXT, "m2", "2026-12-25T10:00:00+08:00", LATER_AT, "12月27日12:00"),
        )
        item, = inbox(self.s)
        self.assertTrue(item["auto"])
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], LATER_AT)
        return item

    def test_withdrawing_applied_delay_shows_times_latest_text_and_restores(self):
        self.delay()
        reversal = "不延期，仍按26日17:00交"
        self.follow(reversal, "m3", "2026-12-25T11:00:00+08:00")

        item, = inbox(self.s)
        self.assertFalse(item["auto"])
        self.assertIn("撤回延期", item["label"])
        self.assertIn("较早", item["label"])
        current, original = item["changes"]["deadline"]
        self.assertEqual(current["at"], LATER_AT)
        self.assertEqual(original["at"], ORIGINAL_AT)
        self.assertEqual(item["source"]["quote"], reversal)
        self.assertEqual(item["latest_quote"], reversal)
        self.assertIn("延期到12月27日", item["previous"]["quote"])
        self.assertTrue(item["earlier_risk"])
        self.assertIn("较早", item["warning"])
        self.assertTrue(item["can_restore"])
        # Nothing is applied without an explicit user decision.
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], LATER_AT)

        resolve(self.s, item["id"], "apply", now_iso())
        task = self.s.get_task("t_demo")
        self.assertEqual(task["deadline"]["at"], ORIGINAL_AT)
        self.assertEqual(task["deadline"]["raw"], "12月26日17:00前")
        self.assertFalse(inbox(self.s))

    def test_withdrawing_applied_delay_allows_keep(self):
        self.delay()
        self.follow(REVERSAL_TEXT, "m3", "2026-12-25T11:00:00+08:00")
        item, = inbox(self.s)
        resolve(self.s, item["id"], "keep", now_iso())
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], LATER_AT)
        self.assertFalse(inbox(self.s))
        self.assertIn("notice_keep", [e["kind"] for e in self.s.task_history("t_demo")])

    def test_acknowledged_delay_can_still_be_withdrawn(self):
        self.delay()
        item, = inbox(self.s)
        resolve(self.s, item["id"], "seen", now_iso())
        self.assertFalse(inbox(self.s))
        self.follow(REVERSAL_TEXT, "m3", "2026-12-25T11:00:00+08:00")
        item, = inbox(self.s)
        self.assertFalse(item["auto"])
        self.assertIn("撤回延期", item["label"])
        resolve(self.s, item["id"], "apply", now_iso())
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], ORIGINAL_AT)

    def test_reversing_an_applied_advance_restores_the_later_original_time(self):
        advanced = "提交申请表提前到12月25日17:00"
        self.follow(
            advanced, "m2", "2026-12-25T10:00:00+08:00",
            self.candidate(advanced, "m2", "2026-12-25T10:00:00+08:00",
                           "2026-12-25T17:00:00+08:00", "12月25日17:00"),
        )
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], "2026-12-25T17:00:00+08:00")
        self.follow("提交申请表不提前，仍按26日17:00交", "m3", "2026-12-25T11:00:00+08:00")
        item, = inbox(self.s)
        self.assertFalse(item["auto"])
        self.assertEqual(item["label"], "撤回提前")
        self.assertFalse(item["earlier_risk"])
        self.assertEqual(item["changes"]["deadline"][0]["at"], "2026-12-25T17:00:00+08:00")
        self.assertEqual(item["changes"]["deadline"][1]["at"], ORIGINAL_AT)
        self.assertIn("核对", item["warning"])
        resolve(self.s, item["id"], "apply", now_iso())
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], ORIGINAL_AT)

    def test_explicit_earlier_time_is_not_overwritten_and_repeated_sync_is_harmless(self):
        self.delay()
        ts = "2026-12-25T11:00:00+08:00"
        candidate = self.candidate(REVERSAL_TEXT, "m3", ts, ORIGINAL_AT, "12月26日17:00")
        self.follow(REVERSAL_TEXT, "m3", ts, candidate)
        # The model supplied the correct earlier time, but the legacy upsert
        # must not bypass the explicit restore decision.
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], LATER_AT)
        item, = inbox(self.s)
        self.assertFalse(item["auto"])
        self.assertEqual(item["changes"]["deadline"][0]["at"], LATER_AT)
        self.assertEqual(item["changes"]["deadline"][1]["at"], ORIGINAL_AT)
        self.assertEqual(sum(t["title"] == "提交申请表" for t in self.s.list_tasks()), 1)

        before = self.s.task_history("t_demo", limit=200)
        self.replay("m3", self.candidate(REVERSAL_TEXT, "m3", ts, ORIGINAL_AT, "12月26日17:00"))
        self.assertEqual([i["id"] for i in inbox(self.s)], [item["id"]])
        self.assertEqual(self.s.task_history("t_demo", limit=200), before)
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], LATER_AT)

        resolve(self.s, item["id"], "apply", now_iso())
        after = self.s.task_history("t_demo", limit=200)
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], ORIGINAL_AT)
        self.replay("m3", self.candidate(REVERSAL_TEXT, "m3", ts, ORIGINAL_AT, "12月26日17:00"))
        self.assertFalse(inbox(self.s))
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], ORIGINAL_AT)
        self.assertEqual(self.s.task_history("t_demo", limit=200), after)

    def test_unexecuted_delay_is_withdrawn_without_a_restore_card(self):
        self.follow(DELAY_TEXT, "m2", "2026-12-25T10:00:00+08:00")
        item, = inbox(self.s)
        self.assertFalse(item["auto"])
        self.assertEqual(item["label"], "延期")
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], ORIGINAL_AT)

        self.follow(REVERSAL_TEXT, "m3", "2026-12-25T11:00:00+08:00")
        self.assertFalse(inbox(self.s))
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], ORIGINAL_AT)
        kinds = [row[0] for row in self.s.conn.execute("SELECT kind FROM task_events ORDER BY id")]
        self.assertIn("notice_superseded", kinds)
        self.assertIn("notice_reversal", kinds)
        self.assertNotIn("notice_auto", kinds)

    def test_manual_time_set_before_reversal_is_not_restored_over(self):
        self.delay()
        self.s.override_deadline("t_demo", "2026-12-25T17:00:00+08:00")
        self.follow(REVERSAL_TEXT, "m3", "2026-12-25T11:00:00+08:00")
        item, = inbox(self.s)
        self.assertFalse(item["auto"])
        self.assertFalse(item["can_restore"])
        self.assertTrue(item["manual_protected"])
        self.assertIn("手动", item["warning"])
        with self.assertRaises(ValueError):
            resolve(self.s, item["id"], "apply", now_iso())
        task = self.s.get_task("t_demo")
        self.assertEqual(task["deadline"]["at"], "2026-12-25T17:00:00+08:00")
        self.assertTrue(task["deadline"]["manual"])
        resolve(self.s, item["id"], "keep", now_iso())
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], "2026-12-25T17:00:00+08:00")
        self.assertFalse(inbox(self.s))

    def test_edit_made_while_restore_card_is_pending_is_protected(self):
        self.delay()
        self.follow(REVERSAL_TEXT, "m3", "2026-12-25T11:00:00+08:00")
        item, = inbox(self.s)
        self.s.override_deadline("t_demo", "2026-12-25T18:00:00+08:00")
        with self.assertRaises(ValueError):
            resolve(self.s, item["id"], "apply", now_iso())
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], "2026-12-25T18:00:00+08:00")
        resolve(self.s, item["id"], "keep", now_iso())
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"], "2026-12-25T18:00:00+08:00")
        self.assertFalse(inbox(self.s))

    def test_withdrawal_wording_is_not_mistaken_for_a_new_delay_or_cancellation(self):
        for text in ("撤回延期，仍按原时间", "取消延期，按原通知12月26日17:00截止", "不再延期"):
            self.assertEqual(classify(text), "", text)


if __name__ == "__main__":
    unittest.main()
