import unittest
from unittest.mock import patch
from tests import test_exam_prep_bounds as fixtures
from tests.test_planner_api import FIXED_NOW, manual_task, point


class TonightTests(unittest.TestCase):
    base = fixtures.ExamPrepBoundTests
    setUp, tearDown, seed, request = base.setUp, base.tearDown, base.seed, base.request
    context, preview, daily_prep, prepare_exam = base.context, base.preview, base.daily_prep, base.prepare_exam
    snapshot = base.snapshot

    def run_plan(self, minutes=None, stop="20:00", **kw):
        rules = {"A":{"estimated_minutes":minutes}} if minutes else {}
        return self.preview(self.context(), changes=[{"op":"stop_work","at":stop}],
            task_rules=rules,availability=[["2026-12-26","19:00","20:00"],
            ["2026-12-27","19:00","21:00"]], **kw)[0]

    def test_completed_today_vs_tomorrow(self):
        task_id, _ = self.daily_prep()
        self.store.complete_task(task_id,at=FIXED_NOW.isoformat())
        before=self.snapshot()
        for stop in ("19:00","23:59"):
            result=self.run_plan(stop=stop)
            self.assertEqual(result["today"]["status"],"free")
            self.assertEqual(result["adoption"]["choices"],[])
            self.assertEqual(result["week_risks"][0]["date"],"2026-12-27")
            self.assertIn("至少差 60",result["week_risks"][0]["detail"])
        self.assertEqual(self.snapshot(),before)

    def test_both_conflict_then_today_feasible(self):
        self.seed([manual_task("A","今天报告",deadline=point("2026-12-26T23:59:00+08:00")),
                   manual_task("B","明天复习",deadline=point("2026-12-27T23:59:00+08:00"))])
        for stop,expected in [("19:30","blocked"),("20:00","feasible")]:
            result=self.run_plan(40,stop,durations={"B":300})
            self.assertEqual(result["status"],"infeasible")
            self.assertEqual(result["today"]["status"],expected)
        self.assertEqual(result["today"]["blocks"][0]["task_id"],"A")
        self.store.complete_task("A",at=FIXED_NOW.isoformat())
        self.assertEqual(self.run_plan(40,durations={"B":300})["today"]["status"],"free")

    def test_unknown(self):
        self.seed([manual_task("A","待估时",deadline=point("2026-12-26T23:59:00+08:00"))])
        self.assertEqual(self.run_plan()["today"]["status"],"unknown")
        with patch("notice_app.planner.tonight.solve_m2",return_value={"status":"unknown"}):
            self.assertEqual(self.run_plan(15)["today"]["status"],"unknown")

    def test_adopted_only_today(self):
        self.seed([manual_task("A","跨日",deadline=point("2026-12-28T23:59:00+08:00"))],
                  {"A":{"at":"2026-12-26T19:00:00+08:00","minutes":60,
                        "segments":[{"at":f"2026-12-{d}T19:00:00+08:00","minutes":60} for d in (26,27)]}})
        self.assertEqual(self.run_plan(stop="19:30")["today"]["status"],"blocked")
        self.assertEqual(self.run_plan()["today"]["finish"],"20:00")

