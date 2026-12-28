from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from notice_app.store import Store
from tests.helpers import make_message


def _task(
    task_id: str = "t_demo",
    *,
    title: str = "提交申请表",
    due: str = "2026-12-26T17:00:00+08:00",
    due_raw: str = "12月26日17:00前",
    evidence_message_id: str = "m_one",
    conversation_id: str = "room1",
    platform: str = "wechat",
    **overrides,
) -> dict:
    evidence = {
        "message_id": evidence_message_id,
        "quote": "请在12月26日17:00前提交申请表。",
        "verified": True,
        "platform": platform,
        "conversation_id": conversation_id,
        "conversation_name": "示例通知群",
        "sender_name": "王老师",
        "timestamp": "2026-12-24T10:00:00+08:00",
        "is_self": False,
    }
    task = {
        "id": task_id,
        "status": "must_do",
        "ai_category": "must_do",
        "title": title,
        "action": "提交申请表",
        "steps": ["打印申请表", "提交申请表"],
        "deadline": {"raw": due_raw, "at": due, "precision": "datetime"},
        "event_start": None,
        "relevance_reason": "通知面向 2025 级本科生",
        "confidence": 0.93,
        "review_flags": [],
        "uncertainties": [],
        "evidence": [evidence],
    }
    task.update(overrides)
    return task


class TestStore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "state.sqlite3")
        self.source_id = self.store.add_source(
            source="wechat",
            account_id="acct",
            conversation_id="room1",
            conversation_name="示例通知群",
        )

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_sources_ingest_commit_and_usage(self):
        again = self.store.add_source(
            source="wechat",
            account_id="acct",
            conversation_id="room1",
            conversation_name="改过名字的群",
        )
        self.assertEqual(again, self.source_id)
        sources = self.store.list_sources()
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["conversation_name"], "改过名字的群")
        self.assertEqual(sources[0]["state"]["status"], "new")

        m1 = make_message("请在12月26日17:00前提交申请表。", id="m_one")
        m2 = make_message("收到。", id="m_two")
        self.assertEqual(self.store.ingest_messages(self.source_id, [m1, m2]), 2)
        self.assertEqual(self.store.ingest_messages(self.source_id, [m1]), 0)
        self.assertEqual([m.id for m in self.store.get_pending_messages(self.source_id)], ["m_one", "m_two"])

        outcome = self.store.commit_success(
            source_id=self.source_id,
            until=1798085000.0,
            analyzed_message_ids=["m_one", "m_two"],
            tasks=[_task()],
            usage={
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "prompt_cache_hit_tokens": 5,
                "total_tokens": 120,
            },
            batch_count=1,
            batches_succeeded=1,
            batches_cached=0,
            new_count=2,
            at="2026-12-24T12:00:00+08:00",
        )
        self.assertEqual(outcome["created"], 1)
        self.assertEqual(outcome["updated"], 0)
        self.assertEqual(self.store.get_pending_messages(self.source_id), [])
        source = self.store.get_source(self.source_id)
        self.assertEqual(source["state"]["status"], "ok")
        self.assertEqual(source["state"]["last_until"], 1798085000.0)
        self.assertEqual(source["state"]["last_analyzed_messages"], 2)
        self.assertEqual(len(self.store.list_tasks()), 1)

        usage = self.store.usage_since("2026-01-01T00:00:00+08:00")
        self.assertEqual(usage["prompt_tokens"], 100)
        self.assertEqual(usage["completion_tokens"], 20)
        self.assertEqual(usage["total_tokens"], 120)
        self.assertEqual(usage["batches"], 1)
        events = self.store.task_events("t_demo")
        self.assertEqual(events[0]["kind"], "created")

    def test_reanalysis_keeps_user_status_and_merges_evidence(self):
        m1 = make_message("请在12月26日17:00前提交申请表。", id="m_one")
        m2 = make_message("再次提醒：请在12月26日17:00前提交申请表。", id="m_two", sender="班长")
        self.store.ingest_messages(self.source_id, [m1, m2])
        self.store.commit_success(
            source_id=self.source_id,
            until=100.0,
            analyzed_message_ids=["m_one"],
            tasks=[_task()],
            at="2026-12-24T12:00:00+08:00",
        )
        self.store.set_user_status("t_demo", "done", at="2026-12-24T12:05:00+08:00")
        second_evidence = dict(_task()["evidence"][0], message_id="m_two")
        updated_task = _task(evidence=[second_evidence], action="补充说明后的动作")
        outcome = self.store.commit_success(
            source_id=self.source_id,
            until=200.0,
            analyzed_message_ids=["m_two"],
            tasks=[updated_task],
            at="2026-12-24T12:10:00+08:00",
        )
        self.assertEqual(outcome["created"], 0)
        self.assertEqual(outcome["updated"], 1)
        tasks = self.store.list_tasks()
        self.assertEqual(len(tasks), 1)
        task = tasks[0]
        self.assertEqual(task["id"], "t_demo")
        self.assertEqual(task["user_status"], "done")
        self.assertEqual(task["action"], "补充说明后的动作")
        self.assertEqual({e["message_id"] for e in task["evidence"]}, {"m_one", "m_two"})
        self.assertEqual(self.store.get_pending_messages(self.source_id), [])

    def test_correction_updates_deadline_without_new_task(self):
        m1 = make_message("请在12月26日17:00前提交申请表。", id="m_one")
        m2 = make_message("更正：截止时间改为12月27日12:00前。", id="m_two")
        self.store.ingest_messages(self.source_id, [m1, m2])
        self.store.commit_success(
            source_id=self.source_id, until=100.0, analyzed_message_ids=["m_one"], tasks=[_task()]
        )
        correction = _task(
            task_id="t_new_deadline",
            due="2026-12-27T12:00:00+08:00",
            due_raw="12月27日12:00前",
            evidence_message_id="m_two",
        )
        correction["evidence"][0]["quote"] = "更正：截止时间改为12月27日12:00前。"
        outcome = self.store.commit_success(
            source_id=self.source_id, until=200.0, analyzed_message_ids=["m_two"], tasks=[correction]
        )
        self.assertEqual(outcome["created"], 0)
        self.assertEqual(outcome["updated"], 1)
        tasks = self.store.list_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["id"], "t_demo")
        self.assertEqual(tasks[0]["deadline"]["at"], "2026-12-27T12:00:00+08:00")
        self.assertEqual(len(tasks[0]["evidence"]), 2)
        events = self.store.task_events("t_demo")
        self.assertIn("updated", {event["kind"] for event in events})

    def test_two_distinct_actions_from_same_message_stay_separate(self):
        self.store.ingest_messages(
            self.source_id, [make_message("请提交申请表，同时核对个人信息。", id="m_one")]
        )
        first = _task("t_apply", title="提交申请表", evidence_message_id="m_one")
        second = _task(
            "t_check_info",
            title="核对个人信息",
            due="2026-12-27T09:00:00+08:00",
            due_raw="12月27日9:00前",
            evidence_message_id="m_one",
        )
        outcome = self.store.commit_success(
            source_id=self.source_id,
            until=100.0,
            analyzed_message_ids=["m_one"],
            tasks=[first, second],
        )
        self.assertEqual(outcome["created"], 2)
        self.assertEqual(len(self.store.list_tasks()), 2)

    def test_user_actions_update_status_snooze_and_deadline(self):
        self.store.ingest_messages(self.source_id, [make_message("请于12月26日17:00前提交申请表。", id="m_one")])
        self.store.commit_success(
            source_id=self.source_id, until=100.0, analyzed_message_ids=["m_one"], tasks=[_task()]
        )
        done = self.store.set_user_status("t_demo", "done", at="2026-12-24T13:00:00+08:00")
        self.assertEqual(done["user_status"], "done")
        self.assertEqual(done["completed_at"], "2026-12-24T13:00:00+08:00")
        reopened = self.store.set_user_status("t_demo", "open")
        self.assertEqual(reopened["user_status"], "open")
        self.assertIsNone(reopened["completed_at"])
        snoozed = self.store.snooze_task("t_demo", "2026-12-25T13:00:00+08:00")
        self.assertEqual(snoozed["snoozed_until"], "2026-12-25T13:00:00+08:00")
        changed = self.store.override_deadline("t_demo", "2026-12-28T09:00:00+08:00")
        self.assertEqual(changed["deadline"]["at"], "2026-12-28T09:00:00+08:00")
        self.assertTrue(changed["review_confirmed"])

    def test_context_excludes_pending_and_removed_source_cascades(self):
        m1 = make_message("旧消息", id="m_old", ts_local="2026-12-24T10:00:00+08:00")
        m2 = make_message("新消息", id="m_new", ts_local="2026-12-24T10:05:00+08:00")
        self.store.ingest_messages(self.source_id, [m1, m2])
        self.store.mark_messages_processed(["m_old"])
        pending = self.store.get_pending_messages(self.source_id)
        self.assertEqual([m.id for m in pending], ["m_new"])
        context = self.store.get_context_messages(self.source_id, pending[0].ts)
        self.assertEqual([m.id for m in context], ["m_old"])
        self.assertTrue(self.store.remove_source(self.source_id))
        self.assertEqual(self.store.list_sources(), [])
        self.assertEqual(self.store.list_tasks(), [])


if __name__ == "__main__":
    unittest.main()
