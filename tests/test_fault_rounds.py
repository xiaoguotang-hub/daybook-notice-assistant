"""Offline sync fault drills. Uses no real chat, GUI, credentials or API calls."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from notice_app import sync_log
from notice_app.exporter import ExporterError, locator
from notice_app.runtime import RuntimeState
from notice_app.server import AppContext, build_state
from notice_app.store import Store
from notice_app.sync import SyncService
from notice_app.visual import Interrupted, VisualError
from notice_parser.config import Settings
from notice_parser.ingest import LoadedInput, RawEnvelope
from tests.helpers import FakeDeepSeek
from tests.test_sync import FakeExporter
from tests.test_visual import source, FakePageScreen, NOW


class FaultRounds(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.store = Store(self.path / "case.db")
        self.addCleanup(self.store.close)
        profile = self.path / "profile.json"
        profile.write_text("{}")
        self.settings = Settings(api_key="fake", cache_enabled=False)
        self.svc = SyncService(self.store, profile_path=profile, settings=self.settings,
                               exporter=FakeExporter([None]), extractor=FakeDeepSeek(lambda *_: []),
                               now_func=lambda: NOW.timestamp())
        self.screen = FakePageScreen([["10:00","一条测试消息"]])

    def wx(self, count=1):
        for i in range(count):
            self.store.add_source(**source(f"测试群{i}"))
        return self.svc.sync_all(visual_screen_factory=lambda:self.screen)

    def qq(self):
        sid = self.store.add_source(source="qq", account_id="test", conversation_type="group",
                                    conversation_id="q", conversation_name="测试")
        self.old = int(NOW.timestamp())-1000
        self.key = f"qq_gaps:{sid}"
        self.row = dict(ts=self.old, conversation_id="q", account_id="test", conversation_type="group",
                        content="测试", source_offset="qq_db:q:group:7")
        self.gaps = {locator(self.row):self.old}
        self.store.set_meta(self.key,json.dumps(self.gaps))
        self.store.commit_success(source_id=sid,until=NOW.timestamp()-10,tasks=[],analyzed_message_ids=[])
        return sid

    def test_reading_notice_gets_only_theme_and_counts_including_retry(self):
        self.store.set_meta("wechat_reading_theme", "garden")
        progress = []
        self.screen.set_reading_progress = lambda *args: progress.append(args)
        self.screen.open_group = Mock(side_effect=[VisualError("模拟", "visual_empty"), None, None])
        self.wx(2)
        self.assertEqual(progress, [("garden",1,2,False), ("garden",2,2,False), ("garden",1,1,True)])
        self.assertEqual(self.screen.closed, 1)

    def test_01_stop_on_title_mismatch(self):
        self.screen.open_group = Mock(side_effect=VisualError("模拟标题变化","visual_title_mismatch"))
        rows = self.wx(2)
        self.assertEqual([r.error_code for r in rows],["visual_title_mismatch","visual_unread"])
        self.assertEqual(self.screen.open_group.call_count,1)

    def test_02_no_retry_after_user_stop(self):
        self.screen.open_group = Mock(side_effect=Interrupted())
        rows = self.wx(3)
        self.assertEqual([r.error_code for r in rows],["visual_interrupted","visual_unread","visual_unread"])
        self.assertEqual(self.screen.open_group.call_count,1)

    def test_03_wheel_stalled_before_anchor(self):
        self.store.set_meta("visual_anchor:1",json.dumps(["旧消息需要定位","最后一行定位文字"]))
        row = self.wx()[0]
        self.assertEqual(row.error_code,"visual_anchor_missing")
        self.assertIsNone(self.store.get_source(1)["state"]["last_until"])

    def test_short_tail_preserves_new_content(self):
        from notice_app.visual import read_group, resume_index
        prefix = ["学期末教学安排和课程信息汇总通知", "本次调整涉及时间和教室", "参加同学注意", "详细说明见群内最新附件"]
        anchor = prefix + ["甲"]
        report = {}
        screen = FakePageScreen([["10:00"]+prefix+["10:30","截止改为明天"]])
        loaded, _, _ = read_group(screen,source(),anchor,NOW,report=report)
        self.assertEqual(report["pages"],1)
        self.assertTrue(report["diagnostic"]["short_tail"])
        self.assertEqual([e.record["content"] for e in loaded.envelopes],["截止改为明天"])
        self.assertIsNone(resume_index(prefix*2,anchor,NOW))
        self.assertIsNone(resume_index(prefix[:3],anchor,NOW))

    def test_stalled_wheel_then_resumes(self):
        from notice_app.visual import read_group
        top = ["10:00","第二条提示"]
        screen = FakePageScreen([top,top,["09:00","第一条定位消息"]+top])
        report = {}
        loaded, _, _ = read_group(screen,source(),["第一条定位消息"],NOW,report=report)
        self.assertEqual(report["diagnostic"]["stalls"],[2])
        self.assertEqual([x.record["content"] for x in loaded.envelopes],["第二条提示"])

    def test_first_read_stalled_wheel_retries_once_and_keeps_older_history(self):
        from notice_app.visual import read_group
        newest = ["12月24日 12:00", "最新消息C"]
        older = ["12月24日 11:00", "较早消息B", "12月24日 12:00", "最新消息C"]
        # The duplicate newest page models one wheel event that did not
        # scroll.  Without a retry, B becomes permanently missing because the
        # new anchor is taken from C.
        screen = FakePageScreen([newest, newest, older])
        report = {}
        loaded, anchor, warning = read_group(screen, source(), [], NOW, report=report)
        self.assertEqual([x.record["content"] for x in loaded.envelopes], ["较早消息B", "最新消息C"])
        self.assertIn(2, report["diagnostic"]["top_checks"])
        self.assertTrue(any("较早消息" in line for line in anchor))

    def test_04_one_temporary_gap(self):
        self.screen.open_group = Mock(side_effect=[VisualError("模拟断屏","visual_page_gap"),None,None])
        self.assertTrue(all(r.ok for r in self.wx(2)))
        self.assertEqual(self.screen.open_group.call_count,3)
        self.assertTrue(sync_log.recent(self.store)[0]["recovered"])

    def test_05_no_recapture_after_model_error(self):
        attempts = []
        def model(*_):
            attempts.append(1)
            if len(attempts)==1:
                raise RuntimeError("test")
            return []
        self.svc.extractor=FakeDeepSeek(model)
        self.assertTrue(self.wx()[0].ok)
        self.assertEqual(len(attempts),2)
        self.assertEqual(len(self.screen.opened),1)

    def test_06_partial_log_write(self):
        log=sync_log.Log(self.store.path,"all")
        with log.path.open("a",encoding="utf8") as f:
            f.write('{"broken":')
        log.emit(None,"storage_error")
        self.assertEqual([r["code"] for r in sync_log.recent(self.store)],["storage_error"])

    def test_07_recheck_must_not_import_neighbours(self):
        self.qq()
        other = dict(self.row,source_offset="qq_db:q:group:8")
        check = LoadedInput([RawEnvelope(other,"other","qq")],"ndjson",1,0,"qq")
        self.svc.exporter.receive_once=Mock(side_effect=[None,check])
        result=self.svc.sync_all()[0]
        self.assertTrue(result.ok)
        self.assertEqual(result.fetched_messages,0)
        self.assertEqual(json.loads(self.store.get_meta(self.key)),self.gaps)

    def test_same_locator_other_second_is_not_recovery(self):
        self.qq()
        row = dict(self.row,ts=self.old+1)
        check = LoadedInput([RawEnvelope(row,"other","qq")],"ndjson",1,0,"qq")
        self.svc.exporter.receive_once=Mock(side_effect=[None,check])
        result=self.svc.sync_all()[0]
        self.assertTrue(result.ok)
        self.assertEqual(result.fetched_messages,0)
        self.assertEqual(json.loads(self.store.get_meta(self.key)),self.gaps)

    def test_08_old_probe_failure_keeps_new_window(self):
        self.qq()
        self.svc.exporter.receive_once=Mock(side_effect=[None,OSError("temporary")])
        result=self.svc.sync_all()[0]
        self.assertTrue(result.ok)
        self.assertEqual(json.loads(self.store.get_meta(self.key)),self.gaps)
        self.assertIn("qq_recheck",[r["code"] for r in sync_log.recent(self.store)])

    def test_09_invalid_gap_metadata(self):
        self.qq()
        self.store.set_meta(self.key,"{")
        result=self.svc.sync_all()[0]
        self.assertFalse(result.ok)
        state=build_state(AppContext(self.store,RuntimeState(),self.settings),include_history=False)
        self.assertTrue(state["ok"])
        self.assertEqual(self.store.get_meta(self.key),"{")

    def test_10_terminal_export_timeout(self):
        self.qq()
        self.svc.exporter.receive_once=Mock(side_effect=ExporterError("timeout","test"))
        result=self.svc.sync_all()[0]
        self.assertEqual(result.error_code,"timeout")
        self.assertEqual(self.svc.exporter.receive_once.call_count,2)
        self.assertEqual(self.store.get_source(1)["state"]["last_until"],NOW.timestamp()-10)
