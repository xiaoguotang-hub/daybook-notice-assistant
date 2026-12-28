import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock,patch
from types import SimpleNamespace
from notice_app import briefing,coverage
from notice_app.store import Store
from notice_app.server import AppContext,build_state
from notice_app.runtime import RuntimeState
from notice_app.safety import checkpoint
from notice_app.reminders import ReminderWorker
from notice_app.recovery import restore_file
from notice_app.backup import create_backup,validate
from notice_app.visual import screen_lines,to_input
from notice_app.supervisor import Supervisor
from notice_parser.pipeline import ExtractionRun,run_extraction
from notice_parser.config import Settings
from notice_parser.client import DeepSeekClient
from notice_parser.tasks import validate_draft
from notice_parser.models import Evidence,TimePoint
from tests.helpers import make_message,FakeDeepSeek
from tests.test_store import _task
from tests.test_tasks import _draft
from tests.test_visual import NOW,source


class Resilience(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"app.sqlite3"
        self.open_store()

    def open_store(self):
        self.db=Store(self.path)
        self.addCleanup(self.db.close)
        self.ctx=AppContext(self.db,RuntimeState(),Settings(api_key=None))

    def test_broken_metadata(self):
        for k in (briefing.KEY,"visual_anchor:1","analysis:1","visual_coverage:1","plan:task","capture:1"):
            self.db.set_meta(k,"{")
        self.db.close()
        self.open_store()
        self.assertEqual(self.db.conn.execute("SELECT count(*) FROM app_meta WHERE key LIKE 'quarantine:%'").fetchone()[0],6)
        self.assertTrue(build_state(self.ctx)["ok"])

    def test_bad_task_and_snapshot(self):
        self.db.save_manual_tasks([_task()])
        with self.db.conn:
            self.db.conn.execute("UPDATE tasks SET deadline_json='{'")
        with self.assertRaises(ValueError):
            validate(self.db.conn)
        self.db.close()
        self.open_store()
        self.assertEqual(self.db.list_tasks()[0]["ai_status"],"needs_review")
        self.assertTrue(build_state(self.ctx)["ok"])

    def test_corrupt_database_recovery(self):
        self.db.save_manual_tasks([_task()])
        with patch.dict(os.environ,NOTICE_BACKUP_DIR=str(self.path.parent/"extra")):
            target=create_backup(self.path)
            self.assertTrue((self.path.parent/"extra"/target.name).exists())
        self.db.close()
        self.path.write_bytes(b"damaged test file")
        archive=restore_file(self.path,target.name)
        self.assertEqual((archive/self.path.name).read_bytes(),b"damaged test file")
        self.open_store()
        self.assertEqual(len(self.db.list_tasks()),1)

    def test_clause(self):
        m=make_message("请提交申请表。\n@所有人 今晚17:00前提交团员名单。各班务必明天上交晚会名单")
        t=_task(evidence_message_id=m.id)
        t["evidence"][0]["quote"]="请提交申请表"
        tasks=checkpoint(self.db,1,[m],{},"test",ExtractionRun(tasks=[t]),[m])
        self.assertEqual(len(tasks),3)
        self.db.save_manual_tasks(tasks)
        self.assertEqual(len(self.db.list_tasks()),3)

    def test_bubbles(self):
        lines=screen_lines([SimpleNamespace(text=t,left=50,top=y,bottom=y+15)
                            for y,t in [(0,"13:00"),(40,"交表"),(95,"下周例会")]])
        loaded=to_input(source(),lines,0,NOW)
        self.assertEqual([e.record["content"] for e in loaded.envelopes],["交表","下周例会"])

    def test_late_notice(self):
        dt=NOW.replace(hour=22,minute=30)
        exam=dt.replace(hour=7,minute=30)+timedelta(days=1)
        self.db.save_manual_tasks([_task(deadline=None,event_start={"at":exam.isoformat()})])
        sender=Mock(return_value=True)
        worker=ReminderWorker(self.db,notifier=sender,now_fn=lambda:dt)
        worker.tick()
        worker.tick()
        self.assertEqual(sender.call_count,1)
        self.assertIn("07:30",sender.call_args.args[1])
        dt=exam.replace(hour=6)
        worker.tick()
        self.assertEqual(sender.call_count,1)
        dt=exam.replace(hour=8)
        worker.tick()
        worker.tick()
        self.assertEqual(sender.call_count,2)
        self.assertIn("已开始",sender.call_args.args[1])

    def test_failed_digest_does_not_block_regular(self):
        now=NOW.replace(hour=22,minute=30)
        self.db.save_manual_tasks([_task(due=(now+timedelta(minutes=15)).isoformat())])
        calls=Mock(side_effect=[False,True])
        worker=ReminderWorker(self.db,notifier=calls,now_fn=lambda:now)
        self.assertEqual(len(worker.tick()),1)
        self.assertEqual(calls.call_count,2)

    def test_change_conflict(self):
        t=_task()
        other=_task("second",conversation_id="room2",due="2026-12-27T17:00:00+08:00")
        for item in (t,other):
            item["evidence"][0]["quote"]="各班班长请在12月26日17:00前提交团员申请表。"
        self.db.save_manual_tasks([t,other])
        state=build_state(self.ctx,include_history=False)
        self.assertEqual(state["reliability"]["linked"],2)
        self.assertTrue(state["tasks"][0]["related"][0]["conflict"])

    def test_tentative(self):
        text="活动暂定9月11日17:00前提交"
        m=make_message(text,id="m")
        task=validate_draft(_draft("m",deadline=TimePoint(raw="9月11日17:00前",local="2026-09-11T17:00:00+08:00",precision="datetime"),evidence=[Evidence(message_id="m",quote=text)]),{"m":m})
        self.assertIn("deadline_ambiguous",task.review_flags)

    def test_split_and_budget(self):
        fake=FakeDeepSeek(lambda *_:[])
        run=run_extraction([make_message("长"*300)],{},fake,model="test",max_chars=100)
        self.assertEqual(fake.calls,4)
        self.assertFalse(run.errors)
        client=DeepSeekClient(Settings(api_key="test"))
        client.deadline=time.monotonic()-1
        with patch.object(client,"_post") as post,self.assertRaises(TimeoutError):
            client.complete("a","b")
        post.assert_not_called()

    def test_restart_is_manual(self):
        self.ctx.worker=Mock()
        self.ctx.worker.is_alive.return_value=False
        sup=Supervisor(self.ctx,Mock(),Mock(),Mock())
        with patch("notice_app.supervisor.SyncWorker") as factory:
            sup.check()
            self.assertTrue(factory.return_value.manual_only)
            factory.return_value.start.assert_called_once()

    def test_query_count(self):
        self.db.save_manual_tasks([_task()])
        with self.db.conn:
            self.db.conn.execute("""WITH RECURSIVE seq(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM seq WHERE x<9999)
              INSERT INTO tasks(id,created_at,updated_at,last_seen_at,ai_status,ai_category,title,user_status)
              SELECT 'history'||x,?, ?, ?, 'must_do','must_do','归档'||x,'done' FROM seq""",[NOW.isoformat()]*3)
        statements=[]
        self.db.conn.set_trace_callback(statements.append)
        start=time.perf_counter()
        state=build_state(self.ctx,include_history=False)
        self.db.conn.set_trace_callback(None)
        self.assertEqual(len(state["tasks"]),10000)
        self.assertLess(len(statements),40)
        print("10k tasks, queries",len(statements),"seconds",round(time.perf_counter()-start,3))
