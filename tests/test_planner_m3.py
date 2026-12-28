"""M3 acceptance. Synthetic tasks, an isolated SQLite database and an ephemeral HTTP port."""
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from notice_app import backup, integrity, reminders
from notice_app.insights import plan_details
from notice_app.planner import adoption
from notice_app.server import serialize_task
from notice_app.store import Store
from tests import test_planner_m2_service as fixture
from tests.test_planner_api import FIXED_NOW, manual_task, point


class AdoptionTest(unittest.TestCase):
    setUp = fixture.M2ServiceTest.setUp
    tearDown = fixture.M2ServiceTest.tearDown
    seed = fixture.M2ServiceTest.seed
    request = fixture.M2ServiceTest.request
    snapshot = fixture.M2ServiceTest.snapshot

    def context(self):
        code, data = self.request("GET", "/api/planner/context")
        self.assertEqual(code, 200)
        return data

    def prepare(self, count=1):
        self.seed([manual_task(i, "报告"+i, deadline=point("2026-12-26T22:00:00+08:00"))
                   for i in "ABC"[:count]], {"A":{"minutes":45}})
        self.payload = dict(mode="real", days=7, input_revision=self.context()["input_revision"],
                            availability=[["2026-12-26","19:00","22:00"]],
                            changes=[dict(op="stop_work",date="2026-12-26",at="21:45")],
                            task_rules={i:dict(estimated_minutes=60 if i=="A" else 30, min_chunk_minutes=30,
                                               max_chunk_minutes=30,max_chunks=2,splittable=True)
                                        for i in "ABC"[:count]}, compare_candidates=True, stress=True)
        before = self.snapshot()
        code, result = self.request("POST", "/api/planner/preview", self.payload)
        self.assertEqual(code, 200, str(result)[:200])
        self.assertEqual(before, self.snapshot())
        choices = result["adoption"]["choices"]
        self.assertTrue(choices, result["adoption"])
        self.undo = dict(action_id="test-plan-00001",confirm=True)
        self.body = dict(self.undo, preview=self.payload, fingerprint=choices[0]["fingerprint"])

    def apply(self, expected=200, **overrides):
        code, data = self.request("POST","/api/planner/apply",dict(self.body, **overrides))
        self.assertEqual(code,expected,data)
        return data

    def test_adopt_remind_repreview_and_undo(self):
        self.prepare()
        initial = self.store.get_task("A")
        result = self.apply()
        self.assertEqual(result["segments"],2)
        task = self.store.get_task("A")
        self.assertEqual(task["deadline"],initial["deadline"])
        self.assertEqual(task["snoozed_until"],initial["snoozed_until"])
        self.assertEqual(task["user_status"],"open")
        self.assertTrue(self.context()["adoptions"][0]["undoable"])
        self.assertEqual(self.apply(), result)
        self.apply(409,fingerprint="different")
        now = FIXED_NOW.replace(hour=19,minute=31)
        self.assertEqual(serialize_task(task,now)["plan"]["at"], task["plan"]["segments"][1]["at"])
        due = reminders.due_reminders([task],now)
        self.assertEqual(sum(x["slot"]=="plan" for x in due),2)
        self.assertTrue(any(x["slot"]=="24h" for x in due))
        self.assertFalse(reminders.due_reminders([task],now,{x["key"] for x in due}))
        digest = reminders.digest([task],now,FIXED_NOW,set())
        self.assertIn("1/2",digest[1])
        self.assertIn("2/2",digest[1])
        p = dict(self.payload,input_revision=self.context()["input_revision"])
        code,r = self.request("POST","/api/planner/preview",p)
        self.assertEqual(code,200,str(r)[:200])
        self.assertEqual(r["coverage"]["included"],0)
        self.assertEqual(r["coverage"]["protected_plans"][0]["reason"],"adopted")
        self.assertFalse(r["adoption"]["choices"])
        for _ in range(2):
            self.assertEqual(self.request("POST","/api/planner/undo",self.undo)[0],200)
        self.assertEqual(self.store.get_task("A")["plan"],initial["plan"])
        self.assertTrue(self.apply()["undone"])
        self.assertFalse(self.context()["adoptions"])

    def test_permissions_stale_and_tampered(self):
        self.prepare()
        before = self.snapshot()
        self.apply(400,confirm=False)
        self.apply(400,preview={"mode":"sample"})
        self.apply(409,fingerprint="not issued")
        self.apply(409,preview=dict(self.payload, availability=[]))
        self.runtime.update(syncing=True)
        self.apply(409)
        self.runtime.update(syncing=False)
        self.assertEqual(self.snapshot(),before)
        self.store.override_deadline("A","2026-12-26T19:15:00+08:00")
        self.apply(409)
        self.assertEqual(self.store.get_task("A")["plan"],{"minutes":45})

    def test_failure_during_third_write_rolls_back(self):
        self.prepare(3)
        before = self.snapshot()
        original = adoption._plan_tx
        def fail(*args, **kwargs):
            original(*args, **kwargs)
            if args[1]=="C":
                raise OSError("synthetic interruption")
        with patch.object(adoption,"_plan_tx",fail):
            with self.assertRaises(OSError):
                adoption.change(self.ctx,self.body)
        for key in ("tasks","events","meta"):
            self.assertEqual(before[key],self.snapshot()[key])
        self.store.close()
        self.ctx.store = self.store = Store(self.store.path)
        self.assertEqual(before["tasks"],self.store.list_tasks())
        self.assertEqual(self.apply()["tasks"],3)

    def test_second_tab_does_not_overwrite_and_post_start_cannot_undo(self):
        self.prepare()
        with ThreadPoolExecutor(2) as ex:
            results = list(ex.map(lambda key:self.request("POST","/api/planner/apply",
                                   dict(self.body,action_id=key))[0],["tab-one-000001","tab-two-000002"]))
        self.assertEqual(sorted(results),[200,409])
        self.ctx.planner_now = FIXED_NOW + timedelta(hours=1)
        a = self.context()["adoptions"][0]
        self.assertFalse(a["undoable"])
        self.assertEqual(self.request("POST","/api/planner/undo",dict(self.undo,action_id=a["id"]))[0],409)

    def test_official_change_suspends_conflicting_segments(self):
        self.prepare(2)
        self.apply()
        self.store.override_deadline("A","2026-12-26T19:15:00+08:00")
        a = self.store.get_task("A")
        self.assertTrue(plan_details(a)["conflict"])
        self.assertFalse(any(x["slot"]=="plan" for x in reminders.due_reminders([a],FIXED_NOW+timedelta(hours=2))))
        self.assertEqual(self.request("POST","/api/planner/undo",self.undo)[0],409)
        self.assertTrue(self.store.get_task("B")["plan"]["segments"])

    def test_legacy_edit_requires_explicit_replacement(self):
        self.prepare()
        self.apply()
        url = "/api/tasks/A/plan"
        self.assertEqual(self.request("POST",url,dict(clear=True))[0],400)
        body = dict(clear=True,replace_adoption=self.undo["action_id"])
        self.assertEqual(self.request("POST",url,body)[0],200)
        self.assertEqual(self.request("POST",url,body)[0],400)
        self.assertFalse(self.context()["adoptions"][0]["undoable"])
        self.assertEqual(self.request("POST","/api/planner/undo",self.undo)[0],409)

    def test_backup_restore_both_generations(self):
        self.prepare()
        old = backup.create_backup(self.store.path)
        self.apply()
        saved = backup.create_backup(self.store.path)
        self.store.set_user_status("A","done")
        self.assertFalse(self.context()["adoptions"][0]["undoable"])
        self.assertFalse(reminders.due_reminders(self.store.list_tasks(),FIXED_NOW+timedelta(hours=1)))
        self.store.restore_from_backup(old)
        self.assertEqual(self.store.get_task("A")["plan"],{"minutes":45})
        self.assertFalse(self.context()["adoptions"])
        self.store.restore_from_backup(saved)
        self.assertEqual(len(self.store.get_task("A")["plan"]["segments"]),2)
        self.assertTrue(self.context()["adoptions"][0]["undoable"])
        self.assertEqual(self.request("POST","/api/planner/undo",self.undo)[0],200)
        with self.assertRaises((ValueError,KeyError)):
            integrity.metadata("planner_action:bad",json.dumps({"items":{}}))

    def test_process_exit_before_commit(self):
        self.prepare(2)
        before = self.snapshot()
        # Kill only this disposable child after it has written A but before it writes B.
        script = """
import json, os, sys
from types import SimpleNamespace
from notice_app.store import Store
from notice_app.planner import adoption
from notice_app.runtime import RuntimeState
from tests.test_planner_api import FIXED_NOW
ctx = SimpleNamespace(store=Store(sys.argv[1]), runtime=RuntimeState(syncing=False), planner_now=FIXED_NOW)
write = adoption._plan_tx
def interrupt(*args):
    write(*args)
    os._exit(73)
adoption._plan_tx = interrupt
adoption.change(ctx,json.load(sys.stdin))
"""
        path = self.store.path
        self.store.close()
        try:
            result = subprocess.run([sys.executable,"-B","-X","utf8","-c",script,str(path)],
                                    input=json.dumps(self.body),capture_output=True,text=True,timeout=20,
                                    cwd=Path(__file__).resolve().parents[1])
            self.assertEqual(result.returncode,73,result.stderr)
        finally:
            self.ctx.store = self.store = Store(path)
        self.assertEqual(self.store.conn.execute("PRAGMA integrity_check").fetchone()[0],"ok")
        for key in ("tasks","events","meta"):
            self.assertEqual(before[key],self.snapshot()[key])

    def test_future_recurrence_stays_virtual(self):
        task = manual_task("R","每日任务",deadline=point("2026-12-26T20:00:00+08:00"))
        task["recurrence"] = dict(freq="daily",time="20:00",precision="datetime",
                                  raw="每天20:00",series_id="series")
        self.seed([task],{"R":{"minutes":30}})
        p = dict(mode="real",input_revision=self.context()["input_revision"],compare_candidates=True,
                 availability=[[(FIXED_NOW+timedelta(days=i)).date().isoformat(),"19:00","20:00"] for i in range(7)])
        code,r = self.request("POST","/api/planner/preview",p)
        self.assertEqual(code,200)
        self.body = dict(action_id="daily-adopt-0001",confirm=True,preview=p,
                         fingerprint=r["adoption"]["choices"][0]["fingerprint"])
        self.assertEqual(self.apply()["tasks"],1)
        self.assertEqual(len(self.store.list_tasks()),1)
        future = self.context()["included_tasks"]
        self.assertEqual(len(future),6)
        self.assertTrue(all(t["virtual"] for t in future))

    def test_in_progress_plan_blocks_reuse_and_respects_dependency(self):
        self.prepare()
        self.apply()
        self.seed([manual_task("B","B",deadline=point("2026-12-26T22:00:00+08:00"))])
        p = dict(self.payload,input_revision=self.context()["input_revision"])
        p["task_rules"]["B"] = dict(estimated_minutes=30,depends_on=["A"])
        p["locked_blocks"] = [dict(task_id="A",start="2026-12-26T19:00:00+08:00",
                                   end="2026-12-26T19:30:00+08:00")]
        self.ctx.planner_now = FIXED_NOW + timedelta(minutes=30)
        code,r = self.request("POST","/api/planner/preview",p)
        self.assertEqual(code,200)
        new = r["adoption"]["choices"][0]["entries"]
        self.assertEqual([t["id"] for t in new],["B"])
        self.assertEqual(new[0]["parts"][0]["at"],"2026-12-26T20:00:00+08:00")
        self.ctx.planner_now += timedelta(hours=1)
        code,r = self.request("POST","/api/planner/preview",p)
        self.assertFalse(r["adoption"]["choices"])
        self.assertIn("计划时段已过",r["adoption"]["reason"])

    def test_backup_path_with_number_sign(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"测试#1"/"db.sqlite3"
            path.parent.mkdir()
            store = Store(path)
            try:
                backup.create_backup(path)
                self.assertTrue(backup.list_backups(path)[0]["restorable"])
            finally:
                store.close()
