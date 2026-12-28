import unittest
import tempfile
from pathlib import Path

from notice_app.store import Store, now_iso
from notice_app.notice_changes import classify, inbox, resolve
from tests.test_store import _task
from tests.helpers import make_message


class Changes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = Store(Path(tmp.name) / "changes.db")
        self.addCleanup(self.s.close)
        self.sid = self.s.add_source(source="wechat", account_id="a", conversation_id="room1", conversation_name="示例通知群")
        self.s.commit_success(source_id=self.sid, until=1, analyzed_message_ids=[], tasks=[_task()])

    def follow(self, text, candidate=None, mid="m2"):
        self.s.ingest_messages(self.sid, [make_message(text, id=mid, ts_local="2026-12-24T12:00:00+08:00")])
        if candidate:
            candidate["evidence"][0].update(quote=text, message_id=mid, timestamp="2026-12-24T12:00:00+08:00")
        self.s.commit_success(source_id=self.sid, until=2, analyzed_message_ids=[mid], tasks=[candidate] if candidate else [])
        return inbox(self.s)

    def test_cancellation_requires_user_and_reopen(self):
        feed = self.follow("提交申请表这次取消")
        self.assertEqual(len(feed), 1)
        self.assertEqual(self.s.get_task("t_demo")["user_status"], "open")
        resolve(self.s,feed[0]["id"],"apply",now_iso())
        self.assertEqual(self.s.get_task("t_demo")["user_status"], "dismissed")
        self.assertFalse(inbox(self.s))
        self.s.set_user_status("t_demo","open")
        self.assertFalse(inbox(self.s))
        with self.assertRaises(ValueError):
            resolve(self.s,feed[0]["id"],"apply",now_iso())

    def test_compare_auto_change(self):
        feed = self.follow("提交申请表延期到12月28日17:00", _task("new", due="2026-12-28T17:00:00+08:00",due_raw="12月28日17:00"))
        self.assertEqual(len(feed),1)
        self.assertTrue(feed[0]["auto"])
        self.assertEqual(feed[0]["changes"]["deadline"][0], _task()["deadline"])
        self.assertIn("申请表", feed[0]["previous"]["quote"])
        resolve(self.s,feed[0]["id"],"seen",now_iso())
        self.assertFalse(inbox(self.s))
        self.assertIn("notice_seen", [e["kind"] for e in self.s.task_history("t_demo")])

    def test_uncertain_time_and_stale_resolution(self):
        feed = self.follow("提交申请表可能延期到12月28日17:00", _task("other", due="2026-12-28T17:00:00+08:00",due_raw="12月28日17:00"))
        self.assertFalse(feed[0]["auto"])
        self.assertEqual(self.s.get_task("t_demo")["deadline"],_task()["deadline"])
        self.s.override_deadline("t_demo", "2026-12-25T18:30:00+08:00")
        with self.assertRaises(ValueError):
            resolve(self.s,feed[0]["id"],"apply",now_iso())
        resolve(self.s,feed[0]["id"],"keep",now_iso())
        self.assertFalse(inbox(self.s))

    def test_same_title_multiple_deadlines_requires_target(self):
        self.s.commit_success(source_id=self.sid, until=1, analyzed_message_ids=[],
                              tasks=[_task("next",due="2027-01-01T17:00:00+08:00",evidence_message_id="m_new")])
        item, = self.follow("提交申请表取消")
        self.assertEqual(set(item["choices"]), {"t_demo","next"})
        with self.assertRaises(ValueError):
            resolve(self.s,item["id"],"apply",now_iso())
        with self.assertRaises(ValueError):
            resolve(self.s,item["id"],"apply",now_iso(),"foreign")
        resolve(self.s,item["id"],"apply",now_iso(),"next")
        self.assertEqual(self.s.get_task("t_demo")["user_status"], "open")
        self.assertEqual(self.s.get_task("next")["user_status"], "dismissed")
        self.assertFalse(inbox(self.s))

    def test_auto_undo_and_duplicate_correction(self):
        def correction():
            return _task("new", due="2026-12-28T17:00:00+08:00",due_raw="12月28日17:00")
        text = "提交申请表延期到12月28日17:00"
        item, = self.follow(text,correction())
        resolve(self.s,item["id"],"undo",now_iso())
        self.assertEqual(self.s.get_task("t_demo")["deadline"], _task()["deadline"])
        self.assertFalse(self.follow(text, correction(), mid="m_replayed"))
        self.assertEqual(self.s.get_task("t_demo")["deadline"], _task()["deadline"])

    def test_old_undo_cannot_roll_back_manual_edit(self):
        item, = self.follow("提交申请表延期到12月28日17:00",
                           _task("new",due="2026-12-28T17:00:00+08:00",due_raw="12月28日17:00"))
        self.s.override_deadline("t_demo", "2026-12-25T17:00:00+08:00")
        with self.assertRaises(ValueError):
            resolve(self.s,item["id"],"undo",now_iso())
        self.assertEqual(self.s.get_task("t_demo")["deadline"]["at"],"2026-12-25T17:00:00+08:00")

    def test_negations_not_cancellations(self):
        for text in ["报名不可取消", "不能取消活动", "时间不会延期", "提交申请表无需取消", "请提前一天准备"]:
            self.assertFalse(classify(text), text)

    def test_no_ai_time_and_wrong_group(self):
        self.assertEqual(classify("提交申请表未取消"), "")
        self.assertEqual(classify("已提交者无需重复提交"), "免重复提交")
        self.assertEqual(classify("仅限班长参加"), "参与范围")
        self.assertEqual(classify("活动材料变更"), "材料变更")
        self.sid = self.s.add_source(source="qq", account_id="a", conversation_id="room1", conversation_name="其他群")
        self.assertFalse(self.follow("提交申请表取消"))

    def test_location_without_model_task_replay(self):
        feed = self.follow("提交申请表地点改为A101")
        self.assertEqual(feed[0]["label"], "地点变更")
        resolve(self.s,feed[0]["id"],"apply",now_iso())
        self.assertIn("A101",self.s.get_task("t_demo")["action"])
        self.assertFalse(self.follow("提交申请表地点改为A101"))
        self.assertEqual(self.s.get_task("t_demo")["deadline"],_task()["deadline"])
