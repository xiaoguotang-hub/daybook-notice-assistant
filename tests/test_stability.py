"""Deterministic synthetic regression cases. No network or chat clients."""
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from notice_app import notice_changes
from notice_app.backup import create_backup, list_backups
from notice_app.maintenance import Maintenance
from notice_app.reminders import due_reminders, ReminderWorker
from notice_app.runtime import RuntimeState
from notice_app.safety import important
from notice_app.store import Store
from notice_app.visual import anchor_for, anchor_index, read_group, same_page, merge_page
from notice_parser.config import Settings, ConfigError
from notice_parser.models import Evidence, TimePoint
from notice_parser.pipeline import failure
from notice_parser.tasks import validate_draft, _matches_literal_time
from tests.helpers import make_message
from tests.test_tasks import _draft, CONTENT
from tests.test_store import _task
from tests.test_visual import FakePageScreen, source, NOW

CASES = [
    ("@所有人 务必今晚提交申请表", True),
    ("各班团支书明天务必上交名单", True),
    ("请大家12月30日18:00前报名", True),
    ("全体同学今天到场签到", True),
    ("@所有人 请各班团支书务必于12月26日17:00前提交团员名单", True),
    ("@所有人 今晚无需提交", False),
    ("@所有人 明天活动取消，不用参加", False),
    ("好的，收到", False),
    ("我明天提交可以吗？", False),
    ("全体成员今天好好休息",False),
]
DATES = [
    ("明天下午3点前","2026-12-26T15:00"),
    ("下周一下午三点半","2026-12-28T15:30"),
    ("下下周一9点","2027-01-04T09:00"),
    ("今天24:00","2026-12-26T00:00"),
    ("48小时内","2026-12-27T10:00"),
    ("本周日15:00","2026-12-27T15:00"),
    ("今晚8点","2026-12-25T20:00"),
    ("后天上午9点","2026-12-27T09:00"),
]
REF = NOW.replace(day=25,hour=10)


class Stability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name)/"test.sqlite3")
        self.addCleanup(self.store.close)
        self.sid = self.store.add_source(source="wechat",account_id="test",conversation_id="room1",conversation_name="测试")

    def commit(self, tasks, messages=()):
        self.store.ingest_messages(self.sid, messages)
        self.store.commit_success(source_id=self.sid,until=REF.timestamp(),tasks=tasks,analyzed_message_ids=[m.id for m in messages])

    def test_weak_and_conflicting_anchors(self):
        page = ["13:10"]+["收到"]*5+["13:15","老师请今晚提交申请表","13:17"]+["收到"]*5
        loaded, _, warning = read_group(FakePageScreen([page]),source(),["收到"]*5,NOW)
        self.assertTrue(warning)
        self.assertIn("申请表",str(loaded.envelopes))
        old = "请在12月26日17:00前提交申请表"
        new = old.replace("17:","18:")
        self.assertEqual(anchor_index([old,new],anchor_for([old])),1)
        self.assertEqual(anchor_index([old,"通知",old],[old]),1)
        self.assertFalse(same_page(["a","b","c",old],["a","b","c",new]))
        self.assertFalse(merge_page(["a","b",old],[new,"a","b"],min_overlap=2)[1])

    def test_date_pairs(self):
        for raw, iso in DATES:
            dt = datetime.fromisoformat(iso+"+08:00")
            self.assertTrue(_matches_literal_time(raw,dt,[REF.timestamp()]),raw)
            self.assertFalse(_matches_literal_time(raw,dt+timedelta(days=1),[REF.timestamp()]),raw)

    def test_wrong_relative_time_requires_review(self):
        text = "请明天下午3点前提交"
        m = make_message(text,id="m",ts_local=REF.isoformat())
        draft = _draft("m",deadline=TimePoint(raw="明天下午3点前",local="2026-12-27T15:00:00+08:00",precision="datetime"),
                       evidence=[Evidence(message_id="m",quote=text)])
        task = validate_draft(draft,{"m":m})
        self.assertEqual(task.status,"needs_review")
        self.assertIn("deadline_literal_mismatch",task.review_flags)

    def test_risk(self):
        for text, label in CASES:
            self.assertEqual(important(text),label,text)

    def test_same_deadline_in_other_group(self):
        for name in ("a","b"):
            m = make_message(CONTENT,id=name,conversation_id=name)
            task = validate_draft(_draft(name),{name:m})
            self.commit([task])
            if name=="a":
                self.store.complete_task(task.id)
        self.assertEqual(sorted(t["user_status"] for t in self.store.list_tasks()),["done","open"])

    def test_same_batch_distinct_groups(self):
        from notice_parser.tasks import assemble_tasks
        msgs = {i:make_message(CONTENT,id=i,conversation_id=i) for i in "ab"}
        self.assertEqual(len(assemble_tasks([_draft(i) for i in msgs],msgs)),2)

    def test_restore_with_safety(self):
        from notice_app.backup import restore_safely
        self.store.set_meta("test","a")
        source = create_backup(self.store.path)
        self.store.set_meta("test","b")
        saved = restore_safely(self.store,source)
        self.assertEqual(self.store.get_meta("test"),"a")
        self.store.restore_from_backup(saved)
        self.assertEqual(self.store.get_meta("test"),"b")

    def test_reversal_invalidates_stale_click(self):
        self.commit([_task()])
        def msg(i, text):
            return make_message(text,id=str(i),conversation_id="room1",ts_local=(REF+timedelta(minutes=i)).isoformat())
        self.commit([], [msg(1,"提交申请表取消")])
        old = notice_changes.inbox(self.store)[0]
        self.commit([], [msg(2,"更正，提交申请表不取消，按原计划执行")])
        self.assertFalse(notice_changes.inbox(self.store))
        with self.assertRaises(ValueError):
            notice_changes.resolve(self.store,old["id"],"accept",REF.isoformat())
        self.assertEqual(self.store.get_task("t_demo")["user_status"],"open")

    def test_event_plan_and_failed_delivery(self):
        self.commit([_task(deadline=None,event_start={"at":(REF+timedelta(minutes=20)).isoformat()})])
        self.store.save_plan("t_demo",{"at":REF.isoformat()})
        sender = Mock(return_value=False)
        worker = ReminderWorker(self.store,notifier=sender,now_fn=lambda:REF)
        self.assertEqual({r["slot"] for r in due_reminders(self.store.list_tasks(),REF)},{"event30","plan"})
        self.assertEqual(worker.tick(),[])
        self.assertFalse(self.store.reminder_sent_keys())
        worker.tick()
        self.assertEqual(sender.call_count,2)
        worker.failures.clear()
        sender.return_value=True
        self.assertEqual(len(worker.tick()),2)
        self.assertEqual(worker.tick(),[])

    def test_hard_stop_during_transaction(self):
        import subprocess, sys
        path = Path(self.store.path).parent/"shutdown.sqlite3"
        script = """
import sys, os
from notice_app.store import Store
s = Store(sys.argv[1])
import json
s.set_meta("capture:1",json.dumps(dict(loaded=dict(envelopes=[]),group=["a","b","c"],until=1,anchor=["saved"],warning="",report={},recheck=False)))
s.conn.execute("BEGIN IMMEDIATE")
s.conn.execute("DELETE FROM app_meta WHERE key='capture:1'")
s.conn.execute("INSERT INTO app_meta VALUES('visual_anchor:1','unsafe')")
os._exit(17)
"""
        result = subprocess.run([sys.executable,"-B","-c",script,str(path)], timeout=10,
                                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        self.assertEqual(result.returncode,17)
        recovered = Store(path)
        self.addCleanup(recovered.close)
        self.assertIn("saved",recovered.get_meta("capture:1"))
        self.assertIsNone(recovered.get_meta("visual_anchor:1"))
        self.assertEqual(recovered.conn.execute("PRAGMA integrity_check").fetchone()[0],"ok")

    def test_backup_and_login(self):
        self.store.set_meta("qq_last_logon","previous")
        saved = create_backup(self.store.path)
        self.store.set_meta("qq_last_logon","current")
        self.store.restore_from_backup(saved)
        self.assertEqual(self.store.get_meta("qq_last_logon"),"current")
        monitor = Maintenance(self.store,RuntimeState(),None,Mock(last_tick=1,failures={}),Settings(api_key=None))
        monitor.tick(REF)
        before = len(list_backups(self.store.path))
        monitor.tick(REF.replace(hour=22,minute=46))
        monitor.tick(REF.replace(hour=22,minute=47))
        self.assertEqual(len(list_backups(self.store.path)),before+1)

    def test_config_and_error_redaction(self):
        for value in ("NaN","Infinity","-3"):
            with patch.dict("os.environ",DEEPSEEK_TIMEOUT_SECONDS=value), self.assertRaises(ConfigError):
                Settings.from_env()
        self.assertEqual(failure(Exception("HTTP 429 PRIVATE"))[0],"rate_limit")
        self.assertNotIn("PRIVATE",failure(Exception("HTTP 402 PRIVATE"))[1])
        from notice_parser.client import DeepSeekError
        for code, kind in (("ai_balance", "balance"), ("ai_not_found", "not_found"),
                           ("ai_request", "request"), ("ai_upstream", "upstream")):
            self.assertEqual(failure(DeepSeekError("safe detail", code=code))[0], kind)

    def test_snooze_undo_and_concurrent_changes(self):
        self.commit([_task()])
        ids=["t_demo"]
        self.store.snooze_task(ids[0],REF.isoformat())
        token = self.store.bulk(ids,"done")
        self.store.bulk(ids,"undo",token)
        self.assertEqual(self.store.get_task(ids[0])["snoozed_until"],REF.isoformat())
        token = self.store.bulk(ids,"dismissed")
        self.store.set_user_status(ids[0],"open")
        with self.assertRaises(ValueError):
            self.store.bulk(ids,"undo",token)


if __name__ == "__main__":
    print("合成样本，仅评价本地规则")
    for label in (True,False):
        sample = [t for t,y in CASES if y==label]
        print("需核对" if label else "普通消息",sum(important(t)==label for t in sample),"/",len(sample))
    unittest.main()
