"""M4/M5 end-to-end HTTP checks with synthetic tasks and an isolated store."""
import unittest
from datetime import timedelta
from unittest.mock import patch

from tests import test_planner_m3 as base
from tests import test_planner_study as study
from tests.test_planner_api import FIXED_NOW
from notice_app import backup, reminders
from notice_app.planner import execution


class Execution(unittest.TestCase):
    setUp=base.AdoptionTest.setUp
    tearDown=base.AdoptionTest.tearDown
    seed=base.AdoptionTest.seed
    request=base.AdoptionTest.request
    context=base.AdoptionTest.context
    prepare=base.AdoptionTest.prepare
    apply=base.AdoptionTest.apply
    snapshot=base.AdoptionTest.snapshot

    def api(self,op,code=200,**kw):
        data=dict(task_id="A",input_revision=self.context()["input_revision"],operation=op,confirm=True)
        data.update(kw)
        status,res=self.request("POST","/api/planner/progress",data)
        self.assertEqual(status,code,res)
        return res

    def card(self):
        return self.context()["execution"]["cards"][0]

    def start(self):
        self.prepare()
        self.apply()
        return self.card()["parts"][0]["at"]

    def draft(self):
        return dict(self.payload,input_revision=self.context()["input_revision"])

    def test_confirm_partial_repair_and_reminders(self):
        at=self.start()
        before=self.context()
        self.api("partial",at=at,minutes=15)
        self.api("partial",409,at=at,minutes=15,input_revision=before["input_revision"])
        self.assertEqual(self.card()["left"],45)
        self.assertEqual(self.context()["execution"]["today"],15)
        self.assertEqual(len([p for p in reminders._points(self.store.get_task("A")) if p[0]=="plan"]),1)
        p=self.draft()
        snap=self.snapshot()
        self.api("preview",409,preview=p)
        choice=self.api("preview",preview=p,short_tail=True)
        self.assertEqual(self.snapshot(),snap)
        self.assertEqual(sum(part["minutes"] for part in choice["parts"]),45)
        self.api("replan",409,preview=p,short_tail=True,fingerprint="tampered")
        self.api("replan",preview=p,short_tail=True,fingerprint=choice["fingerprint"])
        self.assertEqual(self.card()["done"],15)
        self.assertEqual(self.card()["left"],45)
        self.assertEqual(self.card()["parts"],choice["parts"])
        self.assertEqual(self.request("POST","/api/planner/undo",self.undo)[0],409)
        copy=backup.create_backup(self.store.path)
        self.store.restore_from_backup(copy)
        self.assertEqual(self.card()["done"],15)

    def test_skip_delay_undo_and_spent(self):
        at=self.start()
        self.api("skip",at=at)
        self.assertEqual(self.card()["done"],0)
        self.api("undo")
        self.api("delay",at=at,delay=45)
        p=self.draft()
        r=self.api("preview",preview=p)
        self.assertGreaterEqual(r["parts"][0]["at"],"2026-12-26T19:45:00+08:00")
        self.api("undo")
        for part in self.card()["parts"]:
            self.api("complete",at=part["at"],minutes=37)
        card=self.card()
        self.assertEqual((card["left"],card["spent"]),(0,74))
        self.assertFalse(card["parts"])
        self.assertEqual(self.store.get_task("A")["user_status"],"open")
        self.assertFalse(any(x[0]=="plan" for x in reminders._points(self.store.get_task("A"))))
        self.assertFalse(self.context()["execution"]["samples"])
        self.api("undo")
        self.assertEqual(self.card()["spent"],37)

    def test_lock_survives_repair(self):
        self.prepare()
        p=dict(self.payload,locked_blocks=[dict(task_id="A",start="2026-12-26T21:00:00+08:00",end="2026-12-26T21:30:00+08:00")])
        code,r=self.request("POST","/api/planner/preview",p)
        self.assertEqual(code,200,r.get("error"))
        self.apply(preview=p,fingerprint=r["adoption"]["choices"][0]["fingerprint"])
        lock=next(part for part in self.card()["parts"] if part["locked"])
        self.api("delay",409,at=lock["at"],delay=10)
        parts=self.api("preview",preview=self.draft())["parts"]
        self.assertIn(lock,parts)

    def test_invalidation_and_roll_back(self):
        at=self.start()
        self.api("complete",400,at=at,minutes=True)
        self.api("skip",400,at=at,confirm=False)
        self.runtime.update(syncing=True)
        self.api("skip",409,at=at)
        self.runtime.update(syncing=False)
        before=self.snapshot()
        with patch.object(self.store,"_record_task_event_tx",side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                execution.change(self.ctx,dict(task_id="A",operation="skip",at=at,confirm=True,
                                               input_revision=self.context()["input_revision"]))
        self.assertEqual(self.snapshot()["tasks"],before["tasks"])
        self.api("complete",at=at,minutes=35)
        self.store.override_deadline("A","2026-12-26T19:15:00+08:00")
        self.assertTrue(self.card()["conflict"])
        self.assertTrue(any("提前" in text for text in self.context()["execution"]["issues"]))
        self.api("undo",409)
        self.store.set_user_status("A","dismissed")
        self.assertFalse(self.context()["execution"]["cards"])

    def test_no_automatic_credit_and_next_day(self):
        at=self.start()
        self.ctx.planner_now=FIXED_NOW+timedelta(hours=2)
        self.assertEqual(self.card()["missed"],2)
        self.assertEqual(self.card()["done"],0)
        self.api("complete",at=at,minutes=23)
        self.ctx.planner_now+=timedelta(days=1)
        self.assertEqual(self.context()["execution"]["yesterday"],23)
        self.api("undo")
        self.assertEqual(self.context()["execution"]["yesterday"],0)
        self.assertEqual(self.context()["execution"]["today"],0)

    def test_samples_need_five_must_be_confirmed_and_deletable(self):
        def data():
            return self.context()["execution"]
        for n in [15,30,45,60,75]:
            self.assertFalse(data()["estimates"])
            args=dict(kind="报告",place="图书馆",minutes=n,samples_version=data()["samples_version"])
            self.api("sample",400,confirm=False,**args)
            self.api("sample",**args)
            self.api("sample",409,**args)
        self.assertEqual(data()["estimates"],[dict(kind="报告",place="图书馆",count=5,median=45,conservative=60)])
        self.api("sample",kind="报告",place="实验室",minutes=180,samples_version=data()["samples_version"])
        self.assertEqual(len(data()["estimates"]),1)
        self.api("forget",sample_id=data()["samples"][-1]["id"])
        self.assertFalse(data()["estimates"])
        self.assertFalse(self.store.list_tasks())


class MultiWeek(unittest.TestCase):
    setUp=study.StudyTests.setUp
    tearDown=study.StudyTests.tearDown
    seed=study.StudyTests.seed
    request=study.StudyTests.request
    context=study.StudyTests.context
    prepare=study.StudyTests.prepare
    preview=study.StudyTests.preview
    post=study.StudyTests.post
    snapshot=study.StudyTests.snapshot

    def test_cross_year_25_hours_and_protection(self):
        self.prepare()
        before=self.snapshot()
        r=self.preview(prep_weeks=2)
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(sum(p["minutes"] for p in r["parts"]),1500)
        self.assertEqual(r["parts"][-1]["at"][:10],"2027-01-05")
        self.assertEqual(r["shortfall"],0)
        self.post()
        self.assertFalse(self.preview()["fingerprint"])
        self.assertEqual(self.preview(prep_weeks=2)["saved"],r["parts"])
        self.post(operation="progress",done=40)
        self.assertEqual(self.preview(prep_weeks=2)["left"],1460)

    def test_future_course_and_ics(self):
        self.prepare()
        ics="BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:future\nDTSTART:20270103T190000\nDTEND:20270103T223000\nSUMMARY:Review\nEND:VEVENT\nEND:VCALENDAR"
        r=self.preview(prep_weeks=4,ics_include=True,ics_text=ics,
                       timetable_exceptions=[dict(kind="add",title="实习",date="2027-01-04",start="19:00",end="22:30")])
        # The new daily default (08:00–23:00) provides daytime availability, so
        # study can now finish; the ICS Rev/Exam and added internship still
        # block 19:00–22:30 and every part on those days must end by 19:00.
        from datetime import datetime
        moved=[p for p in r["parts"] if p["at"][:10] in ("2027-01-03","2027-01-04")]
        self.assertTrue(moved)
        for part in moved:
            start=datetime.fromisoformat(part["at"])
            end=start+timedelta(minutes=part["minutes"])
            self.assertLessEqual(end, start.replace(hour=19, minute=0, second=0, microsecond=0))
        self.assertEqual(r["shortfall"],0)
        self.assertEqual(sum(p["minutes"] for p in r["parts"]),1500)
        p=dict(self.confirm["preview"],prep_weeks=77)
        self.assertEqual(self.request("POST","/api/planner/preview",p)[0],400)
