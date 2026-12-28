from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from notice_app.exporter import ChatlogKeeper, ExporterError
from notice_app.runtime import RuntimeState
from notice_app.store import Store, SHANGHAI
from notice_app.sync import SyncService
from notice_app.worker import SyncWorker
from notice_parser.cache import ResponseCache
from notice_parser.config import Settings
from notice_parser.models import TimePoint
from notice_parser.pipeline import run_extraction
from notice_parser.tasks import assemble_tasks
from tests.helpers import FakeDeepSeek, make_message
from tests.test_store import _task
from tests.test_sync import FakeExporter, _item, NOW, _local
from tests.test_tasks import CONTENT, _draft


class TestReliability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "test.db")
        self.addCleanup(self.store.close)
        self.profile = self.root / "profile.json"
        self.profile.write_text("{}", encoding="utf8")
        self.source = self.store.add_source(source="qq", account_id="test", conversation_id="test",
                                            conversation_name="示例课程")
        self.clock = NOW

    def service(self, exporter):
        return SyncService(self.store, profile_path=self.profile,
                           settings=Settings(api_key="test", cache_enabled=False),
                           exporter=exporter, extractor=FakeDeepSeek(_item),
                           initial_lookback_seconds=3600, now_func=lambda: self.clock)

    def commit(self, *tasks):
        return self.store.commit_success(source_id=self.source, until=NOW,
                                         analyzed_message_ids=[], tasks=tasks)

    def test_qq_partial_window_keeps_only_readable_content(self):
        from unittest.mock import Mock
        exp = ChatlogKeeper()
        args = dict(source="qq",account_id="a",conversation_type="group",conversation_id="g")
        row = dict(args,content="正常消息",ts=1000,source_offset="one")
        good = dict(event="message",event_id="ok",source="qq",record=row)
        bad = dict(good,event_id="bad",record=dict(row,content="",notice_gap=True,recoverable=True,source_offset="two"))
        end = dict(event="window_end",source="qq",records=2,emitted=2,since=900,until=1100)
        def run(*events):
            exp._run = Mock(return_value=Mock(returncode=0,stdout="\n".join(map(json.dumps,events))))
            return exp.receive_once(**args,since=900,until=1100)
        data = run(good,bad,end)
        self.assertEqual([r.record["content"] for r in data.envelopes],["正常消息"])
        self.assertEqual(list(data.gaps.values()),[1000])
        with self.assertRaises(ExporterError):
            run(good,bad)
        with self.assertRaises(ExporterError):
            run(good,dict(bad,record=dict(bad["record"],conversation_id="other")),end)

    def test_qq_gap_commit_and_exact_recovery(self):
        from notice_app.exporter import QQInput, locator
        from notice_parser.ingest import RawEnvelope
        from unittest.mock import Mock
        row = dict(source_offset="qq_db:test:group:7", content="已恢复", ts=NOW-400,
                   account_id="test", conversation_id="test", conversation_type="group")
        gaps = {locator(row):NOW-400}
        key = f"qq_gaps:{self.source}"
        fake = FakeExporter([])
        fake.receive_once = Mock(side_effect=[
            QQInput([], "ndjson", 0, 0, "qq", gaps), None, None, None,
            QQInput([RawEnvelope(row,"id","qq")], "ndjson", 1, 0, "qq", {})])
        svc = self.service(fake)
        svc.extractor = FakeDeepSeek(lambda *_: [])
        self.assertTrue(svc.sync_all()[0].warning)
        self.assertEqual(json.loads(self.store.get_meta(key)),gaps)
        self.store.add_source(source="qq", account_id="test", conversation_id="other",conversation_name="正常群")
        self.assertEqual(len(svc.sync_all(scope="qq_review")),1)
        self.assertEqual(json.loads(self.store.get_meta(key)),gaps)
        self.assertEqual(fake.receive_once.call_args.kwargs["since"],NOW-400)
        self.assertEqual(fake.receive_once.call_args.kwargs["until"],NOW-399)
        self.assertTrue(svc.sync_all(scope="qq_review")[0].ok)
        self.assertEqual(json.loads(self.store.get_meta(key)),{})
        self.assertFalse(svc.sync_all(scope="qq_review"))

    def test_qq_recheck_preserves_newly_seen_gaps(self):
        from unittest.mock import Mock
        from notice_app.exporter import QQInput, locator
        old = int(self.clock) - 1000
        old_row = {"source_offset": "qq_db:test:group:70", "ts": old}
        new_row = {"source_offset": "qq_db:test:group:71", "ts": old}
        old_token, new_token = locator(old_row), locator(new_row)
        self.commit()
        key = f"qq_gaps:{self.source}"
        fake = FakeExporter([])
        fake.receive_once = Mock(side_effect=[
            QQInput([], "ndjson", 0, 0, "qq", {old_token: old}),
            QQInput([], "ndjson", 0, 0, "qq", {old_token: old, new_token: old}),
        ])
        result = self.service(fake).sync_all()[0]
        gaps = json.loads(self.store.get_meta(key))
        self.assertEqual(gaps, {old_token: old, new_token: old})
        self.assertIn(str(len(gaps)), result.warning or "")

    def test_export_retry_only_failed_id(self):
        self.store.add_source(source="qq", account_id="test", conversation_id="other",conversation_name="后一个群")
        exporter = FakeExporter([ExporterError("timeout","timeout"), None, None])
        results = self.service(exporter).sync_all()
        self.assertEqual([s.ok for s in results],[True,True])
        self.assertEqual([c["conversation_id"] for c in exporter.calls],["test","other","test"])

    def test_first_window_is_pinned_after_restart(self):
        exporter = FakeExporter([ExporterError("timeout", "timeout"), None])
        self.assertFalse(self.service(exporter).sync_all(retry_failed=False)[0].ok)
        self.clock += 86400
        self.assertTrue(self.service(exporter).sync_all()[0].ok)
        self.assertEqual(exporter.calls[0]["since"], exporter.calls[1]["since"])
        self.clock -= 300
        self.assertEqual(self.service(exporter).sync_all()[0].error_code, "clock_rollback")

    def test_recurrence_does_not_inherit_done(self):
        self.commit(_task())
        self.store.set_user_status("t_demo", "done")
        self.commit(_task("next", due="2027-01-02T17:00:00+08:00", evidence_message_id="m_new"))
        self.assertEqual(self.store.get_task("next")["user_status"], "open")
        self.assertEqual(self.store.get_task("t_demo")["user_status"], "done")

    def test_replaying_context_after_correction_does_not_restore_old_time(self):
        self.commit(_task())
        correction = _task("corrected", due="2026-12-25T17:00:00+08:00", evidence_message_id="m_new")
        correction["evidence"][0]["quote"] = "更正，提前至12月25日17:00"
        self.store.snooze_task("t_demo", _local(NOW + 1000))
        self.commit(correction)
        self.commit(_task())
        self.assertEqual(len(self.store.list_tasks()), 1)
        current = self.store.get_task("t_demo")
        self.assertEqual(current["deadline"], correction["deadline"])
        self.assertIsNone(current["snoozed_until"])

    def test_manual_deadline_survives_new_reminder(self):
        self.commit(_task())
        self.store.override_deadline("t_demo", _local(NOW))
        self.commit(_task(evidence_message_id="m_reminder"))
        self.assertEqual(self.store.get_task("t_demo")["deadline"]["at"], _local(NOW))

    def test_literal_clock_cannot_disagree_with_quote(self):
        item = _draft("m", deadline=TimePoint("9月11日（周五）17:00前",
                                                "2026-09-11T18:00:00+08:00", "datetime"))
        task = assemble_tasks([item], {"m": make_message(CONTENT, id="m")})[0]
        self.assertEqual(task.status, "needs_review")
        self.assertIn("deadline_literal_mismatch", task.review_flags)

    def test_invalid_cache_and_bad_model_reply_are_retried(self):
        cache = ResponseCache(self.root / "cache")
        fake = FakeDeepSeek(lambda payload, call: [{"category": []}] if call == 1 else [])
        def extract():
            return run_extraction([make_message("测试")], {}, fake, model="test", cache=cache)
        self.assertEqual(extract().errors[0]["kind"], "item_schema")
        self.assertFalse(extract().errors)
        path, = cache.directory.glob("*.json")
        for content in ["{", '{"items":[{"category":"wrong"}]}']:
            path.write_text(json.dumps({"content": content}), encoding="utf-8")
            self.assertFalse(extract().errors)
        self.assertEqual(extract().batches_cached, 1)
        self.assertEqual(fake.calls, 4)

    def test_unexpected_error_does_not_starve_later_sources(self):
        self.store.add_source(source="wechat", account_id="demo", conversation_id="room",
                              conversation_name="班级通知")
        service = self.service(FakeExporter([None]))
        original = service.sync_source
        def run(source):
            if source["source"] == "qq":
                raise RuntimeError("test")
            return original(source)
        service.sync_source = run
        self.assertEqual([s.ok for s in service.sync_all()], [False, True])

    def test_media_review_is_grouped_by_configured_name(self):
        service = self.service(FakeExporter([[make_message("[图片]", ts_local=_local(NOW))]]))
        service.sync_all()
        media = self.store.recent_unresolved(now=datetime.fromtimestamp(NOW, SHANGHAI))
        self.assertEqual(media["groups"][0]["conversation_name"], "示例课程")
        self.assertEqual(media["groups"][0]["count"], 1)


class TestExporterProtocol(unittest.TestCase):
    def test_truncation_scope_and_frame_counts(self):
        keeper = ChatlogKeeper()
        lines = (Path(__file__).parent / "fixtures/receive_sample.ndjson").read_text(encoding="utf8").strip().splitlines()
        def receive(stream):
            with patch.object(keeper, "_run", return_value=subprocess.CompletedProcess([], 0, stream, "")):
                return keeper.receive_once(source="wechat", account_id="wxid_me_demo",
                                           conversation_type="group", conversation_id="55555@chatroom",
                                           since=1789088300, until=1789088500)
        self.assertEqual(receive("\n".join(lines)).message_events, 2)
        for stream in ["\n".join(lines[:2]), "\n".join(lines[1:]), '{"event":"ready"}',
                       "\n".join(lines).replace("55555", "99999"),
                       "\n".join(lines).replace("1789088500", "1789088600")]:
            with self.assertRaises(ExporterError):
                receive(stream)
        self.assertIsNone(receive(json.dumps(dict(json.loads(lines[-1]), records=0, emitted=0))))

    def test_unavailable_directory_is_a_valid_signal(self):
        keeper = ChatlogKeeper()
        result = subprocess.CompletedProcess([], 1, '{"source":"wechat","available":false}', "")
        with patch.object(keeper, "_run", return_value=result):
            self.assertFalse(keeper.discover("wechat")["available"])
