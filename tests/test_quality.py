from datetime import timedelta
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from notice_app import notice_changes, journal
from notice_app.store import Store
from notice_app.visual import anchor_for,anchor_index,ScreenText,to_input,same_page
from notice_app.safety import checkpoint,important
from notice_app.reminders import digest
from notice_app.quality import assessment
from notice_app.backup import create_backup,protect,prune_backups
from notice_app.maintenance import Maintenance
from notice_app.runtime import RuntimeState
from notice_parser.ingest import normalize_records
from notice_parser.batching import build_batches
from notice_parser.pipeline import ExtractionRun
from tests.test_store import _task
from tests.test_visual import NOW,source
from tests.helpers import make_message


class Quality(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.db=Store(Path(t.name)/"db.sqlite3")
        self.addCleanup(self.db.close)
        self.sid=self.db.add_source(**source())

    def test_sequence(self):
        b=ScreenText("更正，提交申请表不取消，按原计划执行")
        b.boundary=True
        a="提交申请表取消"
        messages=normalize_records(to_input(source(),["13:00",a,b],0,NOW),include_direct=True,conversation_filters=[])[0]
        self.assertEqual([m.content for m in messages],[a,b])
        self.assertEqual([m.content for m in build_batches(messages)[0].messages],[a,b])
        self.db.save_manual_tasks([_task(conversation_id=source()["conversation_id"])])
        self.db.ingest_messages(self.sid,messages)
        self.assertEqual([m.content for m in self.db.get_pending_messages(self.sid)],[a,b])
        self.db.commit_success(source_id=self.sid,until=NOW.timestamp(),tasks=[],analyzed_message_ids=[m.id for m in messages[::-1]])
        self.assertEqual(notice_changes.inbox(self.db),[])
        report=journal.report(self.db,{})
        self.assertEqual(len(report["records"]),2)
        self.assertEqual(report["groups"][0]["history"][0]["total"],2)
        self.assertEqual(self.db.conn.execute("SELECT count(*) FROM task_events WHERE kind='notice_reversal'").fetchone()[0],1)

    def test_same_bubble_reversal(self):
        room=source()["conversation_id"]
        self.db.save_manual_tasks([_task(conversation_id=room)])
        m=make_message("提交申请表取消。更正，提交申请表不取消，按原计划执行",conversation_id=room,ts_local=NOW.isoformat())
        self.db.ingest_messages(self.sid,[m])
        self.db.commit_success(source_id=self.sid,until=m.ts,tasks=[],analyzed_message_ids=[m.id])
        self.assertFalse(notice_changes.inbox(self.db))
        self.assertEqual(self.db.conn.execute("SELECT count(*) FROM task_events WHERE kind='notice_reversal'").fetchone()[0],1)

    def test_chinese_anchor(self):
        for old,new in [("三点","五点"),("东楼","西楼"),("周五","周四"),("线上","线下"),("必须","自愿"),("增加","减少")]:
            first="请所有同学"+old+"到主楼参加培训"
            second=first.replace(old,new)
            self.assertIsNone(anchor_index([second],anchor_for([first])))
            self.assertFalse(same_page([first],[second]))

    def test_action_coverage(self):
        for content in ("@所有人 今晚提交申请表。明天上传证明材料","@所有人 今晚提交申请表。@所有人 明天上传证明材料"):
            msg=make_message(content,id="m_one")
            task=_task()
            task["steps"]=[]
            task["evidence"][0]["quote"]=content
            result=checkpoint(self.db,self.sid,[msg],{},"fake",ExtractionRun(tasks=[task]),[msg])
            self.assertEqual(len(result),2)
            self.assertIn("上传",result[1]["action"])

    def test_negative_clause(self):
        for text in ("@所有人 今晚提交申请表，已提交者无需重复提交","@所有人 明早八点参加培训","全体同学午休前集合"):
            self.assertTrue(important(text),text)
        self.assertFalse(important("@所有人 今晚无需提交申请表"))

    def test_evening_updates(self):
        now=NOW.replace(hour=22,minute=30)
        def exam(i,h):
            return _task(i,deadline=None,event_start={"at":(now+timedelta(hours=h)).isoformat()},user_status="open",ai_status="event",title=i)
        a,b=exam("first",9),exam("second",10)
        sent=digest([a],now,now,set())[2]
        later=now+timedelta(minutes=10)
        _,text,keys=digest([a,b],later,later,sent)
        self.assertIn("second",text)
        self.assertNotIn("first",text)
        self.assertIsNone(digest([a,b],later,later,sent|keys))
        self.assertTrue(digest([exam("first",10),b],later,later,sent|keys))

    def test_role_and_fields(self):
        task=_task(action="请提交到东楼A101，上传两份PDF")
        task["evidence"][0]["quote"]="请班长统计并转发"
        assessment(task,{"m_one":make_message("请班长统计并转发")},{"roles":["团支书"]})
        self.assertIn("scope_check",task["review_flags"])
        self.assertIn("unsupported_detail",task["review_flags"])
        self.assertEqual(task["status"],"needs_review")

    def test_completed_followup(self):
        room=source()["conversation_id"]
        self.db.save_manual_tasks([_task(title="提交实验报告",conversation_id=room)])
        self.db.complete_task("t_demo",at=NOW.isoformat())
        m=make_message("实验报告还需补交纸质版",conversation_id=room,ts_local=(NOW+timedelta(hours=1)).isoformat())
        self.db.ingest_messages(self.sid,[m])
        for _ in range(2):
            self.db.commit_success(source_id=self.sid,until=m.ts,tasks=[],analyzed_message_ids=[m.id])
        self.assertEqual(self.db.get_task("t_demo")["user_status"],"done")
        self.assertEqual(len(self.db.list_tasks()),2)
        self.assertEqual([t["review_flags"] for t in self.db.list_tasks() if t["user_status"]=="open"],[["supplement"]])

    def test_completed_ai_followup(self):
        room=source()["conversation_id"]
        prior=_task(title="提交实验报告",conversation_id=room)
        self.db.save_manual_tasks([prior])
        self.db.complete_task("t_demo",at=NOW.isoformat())
        m=make_message("实验报告还需补交纸质版",conversation_id=room,ts_local=(NOW+timedelta(hours=1)).isoformat())
        t=_task(title="提交实验报告",action="新要求",conversation_id=room,evidence_message_id=m.id)
        t["evidence"][0].update(quote=m.content,timestamp=m.ts_iso)
        self.db.ingest_messages(self.sid,[m])
        self.db.commit_success(source_id=self.sid,until=m.ts,tasks=[t],analyzed_message_ids=[m.id])
        self.assertEqual(self.db.get_task("t_demo")["action"],prior["action"])
        self.assertEqual(len(self.db.list_tasks()),2)

    def test_backup(self):
        self.db.save_manual_tasks([_task(),_task("other",title="周会",evidence_message_id="m2")])
        before=create_backup(self.db.path)
        with self.db.conn:
            self.db.conn.execute("DELETE FROM tasks")
        target=create_backup(self.db.path)
        self.assertTrue((target.parent/"rotation.alert").exists())
        self.assertTrue(before.with_suffix(".keep").exists())
        prune_backups(self.db.path,keep=1)
        self.assertTrue(before.exists())
        protect(self.db.path,before.name,False)
        self.assertFalse(before.with_suffix(".keep").exists())

    def test_shutdown(self):
        monitor=Maintenance(self.db,RuntimeState(),None,Mock(),Mock())
        now=NOW.replace(hour=22,minute=55)
        monitor.shutdown_check(now,now.date().isoformat(),[])
        self.assertTrue(self.db.get_meta("shutdown_check"))
        monitor.shutdown_check(now.replace(minute=58),now.date().isoformat(),[])
        self.assertTrue(self.db.get_meta("final_snapshot"))

    def test_no_duplicate_late_notice(self):
        dt=NOW.replace(hour=22,minute=45)
        task=_task(user_status="open",ai_status="event",deadline=None,event_start={"at":(dt+timedelta(hours=10)).isoformat()})
        keys=digest([task],dt,dt,set())[2]
        self.assertFalse(digest([task],dt,dt,keys))

    def test_feedback(self):
        journal.feedback(self.db,{"tag":"漏掉通知","text":"@所有人 明早八点参加培训"})
        self.assertEqual(journal.replay(self.db)[0]["result"],"符合预期")
