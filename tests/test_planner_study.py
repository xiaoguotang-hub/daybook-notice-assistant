"""Rolling preparation acceptance tests, using only disposable databases."""
import unittest
from datetime import timedelta
from unittest.mock import patch

from notice_app import backup, reminders
from notice_app.insights import build_capacity, plan_details
from notice_app.planner import study
from tests import test_planner_m2_service as fixture
from tests.test_planner_api import FIXED_NOW, manual_task, point


class StudyTests(unittest.TestCase):
    setUp = fixture.M2ServiceTest.setUp
    tearDown = fixture.M2ServiceTest.tearDown
    seed = fixture.M2ServiceTest.seed
    request = fixture.M2ServiceTest.request
    snapshot = fixture.M2ServiceTest.snapshot

    def prepare(self, *, extra=True, stop="2027-01-06T23:59:59+08:00", precision="date"):
        self.ctx.planner_now = FIXED_NOW.replace(hour=14,minute=0)
        self.original = dict(at="2026-12-26T15:00:00+08:00",minutes=1500)
        self.exam = point(stop,precision)
        tasks = [manual_task("exam","材料力学期末考试",status="event",event_start=self.exam)]
        if extra:
            tasks.append(manual_task("other","待补时长活动",status="event",event_start=point("2026-12-27T15:00:00+08:00")))
        self.seed(tasks,{"exam":self.original})

    def context(self):
        status,c=self.request("GET","/api/planner/context?days=7")
        self.assertEqual(status,200)
        return c

    def legacy_availability(self):
        """The old fixed evening template used by the rolling-study fixtures."""
        start = FIXED_NOW.date()
        return [[(start + timedelta(days=i)).isoformat(), "19:00", "22:30"] for i in range(7)]

    def preview(self, **extra):
        c=self.context()
        p=dict(mode="real",input_revision=c["input_revision"],days=7,availability=c["suggested_available"],
               changes=[dict(op="stop_work",date="2026-12-26",at="20:00")],compare_candidates=True,stress=True)
        p.update(extra)
        code,r=self.request("POST","/api/planner/preview",p)
        self.assertEqual(code,200,str(r)[:200])
        row=r["preparation"][0]
        self.confirm=dict(task_id="exam",confirm=True,input_revision=p["input_revision"],operation="schedule",
                          preview=p,fingerprint=row["fingerprint"])
        return row

    def post(self, code=200, **kw):
        payload=dict(self.confirm,**kw)
        if kw.get("operation") in ("progress","undo"):
            payload["input_revision"]=self.context()["input_revision"]
        status,data=self.request("POST","/api/planner/preparation",payload)
        self.assertEqual(status,code,data)

    def test_far_event_and_missing_activity(self):
        self.prepare()
        before=self.snapshot()
        availability = self.legacy_availability()
        r=self.preview(availability=availability)
        self.assertEqual(before,self.snapshot())
        self.assertTrue(r["fingerprint"])
        self.assertEqual(r["until"],"2027-01-06T00:00:00+08:00")
        self.assertEqual(r["parts"][0],dict(at="2026-12-26T19:00:00+08:00",minutes=60))
        self.assertFalse(any(p["at"].startswith("2026-12-27") for p in r["parts"]))
        self.assertEqual(sum(p["minutes"] for p in r["parts"]),885)
        self.assertEqual((r["later"],r["shortfall"]),(4,615))
        self.assertTrue(any(p["at"].startswith("2026-12-27") for p in self.preview(availability=availability, durations={"other":60})["parts"]))

    def test_early_start_and_busy_windows(self):
        self.prepare(extra=False)
        windows=self.context()["suggested_available"]
        windows[0][1]="13:00"
        r=self.preview(availability=windows,weekly_classes=[dict(id="c",title="课",weekday=6,start="15:00",end="16:00",weeks="all")])
        self.assertEqual(r["parts"][0]["at"],"2026-12-26T16:00:00+08:00")
        for a,b in zip(r["parts"],r["parts"][1:]):
            self.assertLessEqual(study.dt(a["at"])+timedelta(minutes=a["minutes"]),study.dt(b["at"]))

    def test_progress_reschedule_restore_and_undo(self):
        self.prepare()
        self.preview()
        self.post()
        self.post(409)
        self.post(operation="progress",done=40)
        row=self.preview()
        self.assertEqual(row["left"],1460)
        self.assertEqual(row["left"],sum(p["minutes"] for p in row["parts"])+row["shortfall"])
        snapshot=backup.create_backup(self.store.path)
        self.post(operation="undo")
        self.assertEqual(self.preview()["done"],0)
        self.store.restore_from_backup(snapshot)
        self.assertEqual(self.preview()["done"],40)
        self.post()
        t=self.store.get_task("exam")
        self.assertEqual(t["event_start"],self.exam)
        self.assertEqual(t["plan"]["minutes"],1500)
        self.assertEqual(t["plan"]["at"],self.original["at"])
        self.assertEqual(t["user_status"],"open")

    def test_invalid_stale_and_conflict(self):
        self.prepare()
        self.preview()
        self.post(400,confirm=False)
        self.post(409,fingerprint="changed")
        self.post(400,operation="progress",done=1501)
        self.post(400,operation="progress",done=True)
        self.runtime.update(syncing=True)
        self.post(409)
        self.runtime.update(syncing=False)
        self.store.set_user_status("exam","done")
        self.post(409)
        self.assertFalse(self.context()["preparation"])
        self.assertEqual(self.store.get_task("exam")["plan"],self.original)

    def test_time_does_not_count_as_progress_or_mark_event_done(self):
        self.prepare()
        availability = self.legacy_availability()
        self.preview(availability=availability)
        self.post()
        self.ctx.planner_now=FIXED_NOW.replace(hour=20,minute=1)
        r=self.preview(availability=availability)
        self.assertEqual(r["elapsed"],1)
        self.assertEqual(r["left"],1500)
        self.post(operation="progress",done=1500)
        t=self.store.get_task("exam")
        self.assertEqual(t["user_status"],"open")
        self.assertFalse(self.preview()["parts"])
        self.assertFalse(any(x[0]=="plan" for x in reminders._points(t)))

    def test_notification_conflict_and_reminders(self):
        self.prepare()
        r=self.preview()
        self.post()
        t=self.store.get_task("exam")
        self.assertEqual([x[1] for x in reminders._points(t) if x[0]=="plan"],[p["at"] for p in r["parts"]])
        counts=build_capacity([dict(t,display_status="event")],self.ctx.planner_now)
        self.assertEqual([d["plan_count"] for d in counts],[1,0,1,1,1,1,1])
        changed=dict(t,event_start=point("2026-12-28T23:59:59+08:00","date"))
        self.assertTrue(plan_details(changed)["conflict"])
        self.assertFalse(any(x[0]=="plan" for x in reminders._points(changed)))
        self.assertTrue(study.projects([changed],self.ctx.planner_now)[0]["changed"])
        self.assertFalse(study.projects([changed],self.ctx.planner_now)[0]["undoable"])

    def test_shortfall_and_exact_exam_time(self):
        self.prepare(extra=False,stop="2026-12-27T19:40:00+08:00",precision="datetime")
        r=self.preview(availability=self.legacy_availability(), durations={"exam":60})
        self.assertEqual(r["later"],0)
        self.assertEqual(r["shortfall"],1400)
        self.assertEqual(r["parts"][-1]["minutes"],40)
        self.assertTrue(r["fingerprint"])
        self.post()
        self.post(operation="undo")
        self.assertEqual(self.store.get_task("exam")["plan"],self.original)

    def test_atomic_rollback_and_legacy_plan_guard(self):
        self.prepare()
        self.preview()
        before=self.snapshot()
        with patch.object(self.store,"_record_task_event_tx",side_effect=OSError("synthetic interruption")):
            with self.assertRaises(OSError):
                study.change(self.ctx,self.confirm)
        self.assertEqual(self.snapshot()["tasks"],before["tasks"])
        self.post()
        self.assertEqual(self.request("POST","/api/tasks/exam/plan",dict(clear=True))[0],400)
        self.assertIn("study",self.store.get_task("exam")["plan"])
