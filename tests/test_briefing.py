"""Offline end-to-end exercise of the durable sync brief."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from notice_app import briefing
from notice_app.runtime import RuntimeState
from notice_app.store import Store, SHANGHAI
from notice_app.server import AppContext, build_state, serialize_task
from notice_app.sync import SyncService
from notice_app.notice_changes import inbox
from notice_parser.config import Settings
from tests.test_store import _task
from tests.test_sync import FakeExporter, _item
from tests.test_visual import FakePageScreen, source
from tests.helpers import FakeDeepSeek, make_message

NOW = datetime(2026, 12, 24, 12, tzinfo=SHANGHAI)


class TestBriefing(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.dir = Path(root.name)
        self.store = Store(self.dir / "test.sqlite3")
        self.addCleanup(lambda: self.store.close())
        self.sid = self.store.add_source(source="qq", account_id="demo", conversation_id="room1",
                                         conversation_name="示例通知群")
        self.profile = self.dir / "profile.json"
        self.profile.write_text("{}", encoding="utf-8")
        self.settings = Settings(api_key="test", cache_enabled=False)

    def service(self, exporter):
        return SyncService(self.store, profile_path=self.profile, settings=self.settings, exporter=exporter,
                           extractor=FakeDeepSeek(_item), now_func=lambda: NOW.timestamp())

    def args(self, now=NOW):
        return [serialize_task(t, now) for t in self.store.list_tasks()], inbox(self.store), now

    def brief(self, now=NOW):
        return briefing.build(self.store, *self.args(now))

    def read(self, *tokens):
        return briefing.acknowledge(self.store, tokens, *self.args())

    def run_tasks(self, tasks, count=1):
        with briefing.cycle(self.store,self.store.list_sources(),"all", NOW.isoformat):
            self.store.commit_success(source_id=self.sid, until=1, tasks=tasks,
                                      analyzed_message_ids=[], new_count=count)

    def test_real_service_replay_restart_and_race(self):
        first = make_message("请在12月26日17:00前提交申请表。",id="1",ts_local=NOW.isoformat())
        next_msg = make_message("更正：提交申请表截止时间改为12月27日12:00前。", id="2",
                                ts_local=(NOW + timedelta(seconds=5)).isoformat())
        svc = self.service(FakeExporter([[first],[first],[first,next_msg]]))
        self.assertFalse(self.brief()["items"])
        self.assertTrue(svc.sync_all()[0].ok)
        initial = self.brief()
        token = initial["items"][0]["token"]
        self.assertEqual(initial["last"]["new"], 1)
        self.assertEqual(initial["last"]["qq"], 1)
        self.assertEqual(initial["items"][0]["category"],"new")
        svc.sync_all()
        brief = self.brief()
        self.assertTrue(brief["items"][0]["previous"])
        self.assertEqual(brief["unread"],1)
        self.assertEqual(brief["last"]["messages"],0)
        self.assertEqual(brief["last"]["change"],0)
        svc.sync_all()
        self.assertEqual(self.read(token),0)
        final = self.brief()
        self.assertEqual(final["unread"],1)
        self.assertEqual(final["last"]["change"],1)
        self.assertEqual(final["last"]["new"],0)
        self.assertEqual(final["items"][0]["category"],"change")
        self.assertEqual(self.read(final["items"][0]["token"]),1)
        self.store.close()
        self.store = Store(self.dir / "test.sqlite3")
        self.assertEqual(self.brief()["unread"],0)
        self.assertEqual(self.brief()["last"],final["last"])
        self.assertEqual(self.brief(NOW+timedelta(days=2,hours=2))["unread"],1)

    def test_no_baseline_flood_urgent_exclusions_and_read(self):
        self.store.save_manual_tasks([_task("next")])
        self.assertEqual(self.brief()["unread"],0)
        self.store.override_deadline("next",(NOW+timedelta(hours=3)).isoformat())
        item, = self.brief()["items"]
        self.assertEqual(item["category"],"urgent")
        self.assertEqual(self.read(item["token"]),1)
        self.assertEqual(self.store.get_task("next")["user_status"],"open")
        self.assertEqual(self.brief(NOW+timedelta(hours=4))["unread"],1)
        self.store.snooze_task("next",(NOW+timedelta(hours=1)).isoformat())
        self.assertEqual(self.brief()["items"],[])
        self.store.set_user_status("next","done")
        self.assertEqual(self.brief()["items"],[])

    def test_manual_during_sync_not_new_or_changed(self):
        with briefing.cycle(self.store,self.store.list_sources(),"all",NOW.isoformat):
            self.store.save_manual_tasks([_task()])
            self.store.commit_success(source_id=self.sid, until=1, tasks=[_task()], analyzed_message_ids=[])
        self.assertFalse(self.brief()["items"])
        self.run_tasks([_task(evidence_message_id="m_other")])
        self.assertEqual(self.brief()["last"]["change"],0)

    def test_partial_and_interrupted(self):
        self.store.add_source(**source("微信群"))
        svc = self.service(FakeExporter([None]))
        svc.sync_all(visual_screen_factory=lambda: FakePageScreen([["请务必交表"]]))
        last = self.brief()["last"]
        self.assertEqual((last["total"], last["ok"], last["partial"]), (2,2,1))
        svc.sync_all(scope="wechat",visual_screen_factory=None)
        last = self.brief()["last"]
        self.assertEqual((last["total"],last["ok"],last["failed"]),(1,0,1))
        with self.assertRaises(RuntimeError):
            with briefing.cycle(self.store,self.store.list_sources(),"all",NOW.isoformat):
                self.store.commit_success(source_id=self.sid,until=1,tasks=[_task()],analyzed_message_ids=[])
                raise RuntimeError("interruption")
        last = self.brief()["last"]
        self.assertEqual((last["interrupted"],last["failed"],last["new"]),(True,1,1))
        # A killed process may also leave a running record before finally.
        data = json.loads(self.store.get_meta(briefing.KEY))
        data["running"] = dict(last, items={}, ok=0)
        self.store.set_meta(briefing.KEY,json.dumps(data))
        self.store.close()
        self.store = Store(self.dir / "test.sqlite3")
        self.assertEqual(self.brief()["last"]["failed"],2)
        self.assertEqual(self.brief()["unread"],1)

    def test_review_does_not_mark_cancel(self):
        self.run_tasks([_task(platform="qq")])
        self.store.ingest_messages(self.sid,[make_message("这次提交申请表取消",id="m2",ts_local=NOW.isoformat())])
        with briefing.cycle(self.store,self.store.list_sources(),"all",NOW.isoformat):
            self.store.commit_success(source_id=self.sid,until=1,tasks=[],analyzed_message_ids=["m2"])
        b = self.brief()
        self.assertEqual(b["last"]["review"],1)
        self.assertEqual(b["items"][0]["category"],"review")
        self.assertEqual(self.read(b["items"][0]["token"]),1)
        self.assertEqual(len(inbox(self.store)),1)
        self.assertEqual(self.store.get_task("t_demo")["user_status"],"open")

    def test_plan_independent_and_visible(self):
        self.store.save_manual_tasks([_task()])
        self.store.save_plan("t_demo",{"at":NOW.isoformat(),"minutes":30})
        self.assertEqual(self.brief()["items"][0]["category"],"plan")
        app = AppContext(self.store, RuntimeState(), self.settings)
        self.assertIn("briefing",build_state(app, include_history=False))
