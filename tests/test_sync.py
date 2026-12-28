from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from notice_app.exporter import ExporterError
from notice_app.store import SHANGHAI, Store
from notice_app.sync import SyncService
from notice_parser.config import Settings
from notice_parser.ingest import LoadedInput, RawEnvelope
from tests.helpers import FakeDeepSeek, make_message


NOW = 1798084800  # 2026-12-24 12:00:00 +08:00


def _local(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, SHANGHAI).isoformat()


def _item(payload, call_number):
    messages = payload["messages"]
    candidates = [
        message
        for message in messages
        if "提交申请表" in message["text"] or "截止时间" in message["text"]
    ]
    target = candidates[-1]
    if "更正" in target["text"]:
        due_local = "2026-12-27T12:00:00+08:00"
        due_raw = "12月27日12:00前"
        quote = target["text"]
    else:
        due_local = "2026-12-26T17:00:00+08:00"
        due_raw = "12月26日17:00前"
        quote = target["text"]
    return [
        {
            "category": "must_do",
            "title": "提交申请表",
            "action": "提交申请表",
            "steps": [],
            "deadline": {"raw": due_raw, "local": due_local, "precision": "datetime"},
            "event_start": None,
            "relevance_reason": "通知面向 2025 级本科生",
            "confidence": 0.94,
            "evidence": [{"message_id": target["id"], "quote": quote}],
            "uncertainties": [],
        }
    ]


class FakeExporter:
    available = True

    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []

    def describe(self):
        return {"available": True, "mode": "fake"}

    def receive_once(self, **kwargs):
        self.calls.append(dict(kwargs))
        if not self.pages:
            raise AssertionError("fake exporter has no more pages")
        page = self.pages.pop(0)
        if isinstance(page, Exception):
            raise page
        if page is None:
            return None
        envelopes = []
        for index, message in enumerate(page):
            envelopes.append(
                RawEnvelope(
                    record={
                        "account_id": kwargs["account_id"],
                        "conversation_type": kwargs["conversation_type"],
                        "conversation_id": kwargs["conversation_id"],
                        "sender_name": message.sender_name,
                        "is_self": message.is_self,
                        "ts": message.ts,
                        "ts_iso": message.ts_iso,
                        "content": message.content,
                        "source_offset": message.source_offset or message.id,
                    },
                    event_id=f"evt-{message.id}",
                    source=kwargs["source"],
                    ordinal=index,
                )
            )
        return LoadedInput(
            envelopes=envelopes,
            file_format="ndjson",
            message_events=len(envelopes),
            ignored_events=0,
            source_hint=kwargs["source"],
        )


class TestSyncService(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.store = Store(root / "state.sqlite3")
        self.source_id = self.store.add_source(
            source="wechat",
            account_id="acct",
            conversation_id="20001@chatroom",
            conversation_name="XX学院2025级通知群",
        )
        self.profile = root / "profile.json"
        self.profile.write_text(
            json.dumps({"name": "小林", "grade": "2025级本科生"}, ensure_ascii=False),
            encoding="utf-8",
        )
        self.settings = Settings(
            api_key="test-key",
            cache_enabled=False,
            model="deepseek-flash",
        )
        self.clock = [float(NOW)]
        self.hello = make_message(
            "大家好", id="chat-hello", ts_local=_local(NOW - 120), conversation_id="20001@chatroom"
        )
        self.notice = make_message(
            "请在12月26日17:00前提交申请表。",
            id="chat-notice",
            ts_local=_local(NOW - 30),
            conversation_id="20001@chatroom",
        )
        self.received = make_message(
            "收到。",
            id="chat-received",
            ts_local=_local(NOW + 10),
            conversation_id="20001@chatroom",
        )
        self.correction = make_message(
            "更正：提交申请表截止时间改为12月27日12:00前。",
            id="chat-correction",
            ts_local=_local(NOW + 90),
            conversation_id="20001@chatroom",
        )

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def _service(self, exporter, extractor, *, initial_lookback=3600, overlap=120):
        return SyncService(
            self.store,
            profile_path=self.profile,
            settings=self.settings,
            exporter=exporter,
            extractor=extractor,
            cache=None,
            overlap_seconds=overlap,
            initial_lookback_seconds=initial_lookback,
            now_func=lambda: self.clock[0],
        )

    def test_incremental_sync_creates_task_then_merges_context_and_corrections(self):
        exporter = FakeExporter(
            [
                [self.hello, self.notice],
                [self.notice, self.received],
                [self.notice, self.received, self.correction],
            ]
        )
        extractor = FakeDeepSeek(_item)
        service = self._service(exporter, extractor)

        first = service.sync_all()[0]
        self.assertTrue(first.ok)
        self.assertEqual(first.new_messages, 2)
        self.assertEqual(first.analyzed_messages, 2)
        self.assertEqual(first.created, 1)
        self.assertEqual(exporter.calls[0]["since"], NOW - 3600)
        self.assertEqual(exporter.calls[0]["until"], NOW)
        tasks = self.store.list_tasks()
        self.assertEqual(len(tasks), 1)
        task = tasks[0]
        self.assertEqual(task["title"], "提交申请表")
        self.assertEqual(task["deadline"]["at"], "2026-12-26T17:00:00+08:00")
        self.assertEqual(task["evidence"][0]["conversation_name"], "XX学院2025级通知群")
        self.assertEqual(self.store.get_source(self.source_id)["state"]["last_until"], float(NOW))
        self.assertEqual(self.store.get_pending_messages(self.source_id), [])

        # Overlap returns the already-processed notice plus one new "收到".
        # The context message may be re-extracted, but it must update the same task.
        self.clock[0] = float(NOW + 60)
        second = service.sync_all()[0]
        self.assertTrue(second.ok)
        self.assertEqual(second.new_messages, 1)
        self.assertEqual(second.analyzed_messages, 1)
        self.assertEqual(second.created, 0)
        self.assertEqual(second.updated, 1)
        self.assertEqual(len(self.store.list_tasks()), 1)
        self.assertEqual(exporter.calls[1]["since"], NOW - 120)
        self.assertEqual(exporter.calls[1]["until"], NOW + 60)
        self.assertEqual(self.store.get_source(self.source_id)["state"]["last_until"], float(NOW + 60))

        # A correction arriving later has a changed deadline; it must update the
        # existing task rather than creating a duplicate.
        self.clock[0] = float(NOW + 120)
        third = service.sync_all()[0]
        self.assertTrue(third.ok)
        self.assertEqual(third.new_messages, 1)
        self.assertEqual(third.created, 0)
        self.assertEqual(third.updated, 1)
        tasks = self.store.list_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["id"], task["id"])
        self.assertEqual(tasks[0]["deadline"]["at"], "2026-12-27T12:00:00+08:00")
        self.assertEqual(len(tasks[0]["evidence"]), 2)
        self.assertEqual(exporter.calls[2]["since"], NOW - 60)

    def test_exporter_error_is_recorded_without_advancing_cursor(self):
        exporter = FakeExporter([ExporterError("source_unavailable", "微信未登录")])
        service = self._service(exporter, FakeDeepSeek(_item))
        result = service.sync_all()[0]
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "source_unavailable")
        source = self.store.get_source(self.source_id)
        self.assertEqual(source["state"]["status"], "error")
        self.assertIsNone(source["state"]["last_until"])
        self.assertEqual(self.store.list_tasks(), [])

    def test_second_pass_reuses_successful_model_batch_without_disk_cache(self):
        calls = []
        def respond(payload, call):
            calls.append(payload)
            if len(calls) == 2:
                raise RuntimeError("temporary")
            return []
        exporter = FakeExporter([[self.hello,self.notice]])
        svc = self._service(exporter,FakeDeepSeek(respond))
        svc.max_messages = 1
        svc.overlap_messages = 0
        result = svc.sync_all()[0]
        self.assertTrue(result.ok)
        self.assertEqual(len(exporter.calls),1)
        self.assertEqual(len(calls),3)
        self.assertEqual(calls[1],calls[2])
        self.assertEqual(result.batches_cached,1)

    def test_ai_failure_keeps_messages_pending_for_retry(self):
        exporter = FakeExporter([[self.notice]])

        class FailingExtractor:
            def complete(self, system_prompt, user_prompt):
                raise RuntimeError("simulated model outage")

        service = self._service(exporter, FailingExtractor())
        result = service.sync_all()[0]
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "ai_model_call")
        source = self.store.get_source(self.source_id)
        self.assertIsNone(source["state"]["last_until"])
        self.assertEqual(source["state"]["status"], "error")
        self.assertEqual(len(self.store.get_pending_messages(self.source_id)), 1)
        self.assertEqual(self.store.list_tasks(), [])

    def test_quiet_window_with_no_messages_advances_cursor_without_usage(self):
        exporter = FakeExporter([None])
        service = self._service(exporter, FakeDeepSeek(_item))
        result = service.sync_all()[0]
        self.assertTrue(result.ok)
        self.assertEqual(result.new_messages, 0)
        source = self.store.get_source(self.source_id)
        self.assertEqual(source["state"]["status"], "ok")
        self.assertEqual(source["state"]["last_until"], float(NOW))
        usage = self.store.usage_since("2026-01-01T00:00:00+08:00")
        self.assertEqual(usage["batches"], 0)

    def test_media_placeholder_is_recorded_as_unresolved(self):
        media = make_message(
            "[图片]",
            id="chat-image",
            ts_local=_local(NOW - 20),
            conversation_id="20001@chatroom",
        )
        exporter = FakeExporter([[self.notice, media]])
        service = self._service(exporter, FakeDeepSeek(_item))
        result = service.sync_all()[0]
        self.assertTrue(result.ok)
        self.assertEqual(result.new_messages, 1)
        reminder = self.store.recent_unresolved(
            days=7, now=datetime.fromtimestamp(NOW, SHANGHAI)
        )
        self.assertEqual(reminder["recent_7d"], 1)


if __name__ == "__main__":
    unittest.main()
