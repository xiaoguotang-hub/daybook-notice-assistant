import unittest
from tests import test_planner_m2_service as fixture
from tests.test_planner_api import manual_task, point, FIXED_NOW
from notice_app.planner.service import preview_for_store


class CommuteTests(unittest.TestCase):
    base = fixture.M2ServiceTest
    tearDown, seed = base.tearDown, base.seed

    def setUp(self):
        self.base.setUp(self)
        self.ctx.planner_now = FIXED_NOW.replace(hour=9, minute=53)
        self.seed([
            manual_task("A", "材料力学复习", deadline=point("2026-12-26T23:59:00+08:00")),
            manual_task("B", "学代会", status="event", event_start=point("2026-12-26T13:30:00+08:00")),
            manual_task("C", "物理家教", status="event", event_start=point("2026-12-26T16:00:00+08:00")),
        ])
        cafe, center, dorm = "魔方咖啡馆", "学生文化中心", "西山一号学生宿舍"
        self.req = {
            "mode": "real", "availability": [["2026-12-26", "09:00", "22:30"]],
            "durations": {"A": 180, "B": 120, "C": 120},
            "task_rules": {"A": {"location": cafe}, "B": {"location": center}, "C": {"location": dorm}},
            "travel_times": [{"from": a, "to": b, "minutes": m}
                             for x, y, m in [(cafe, dorm, 30), (dorm, center, 16)]
                             for a, b in [(x, y), (y, x)]],
            "changes": [{"op": "stop_work", "at": "19:54"}],
        }

    def today(self):
        return preview_for_store(self.store, self.req, now=self.ctx.planner_now)["today"]

    def test_known_commute_and_replay(self):
        day = self.today()
        self.assertEqual(day["status"], "blocked")
        self.assertEqual((day["travel"]["required"], day["travel"]["gap"]), (46, 30))
        for item in ("差 16 分钟", "物理家教", "18:30–21:30"):
            self.assertIn(item, day["reason"])
        self.assertEqual(day["suggestion"]["at"], "21:30")
        self.req["changes"][0]["at"] = day["suggestion"]["at"]
        self.assertEqual(self.today()["status"], "feasible")

    def test_unknown_route(self):
        self.req["travel_times"] = self.req["travel_times"][2:]
        day = self.today()
        self.assertEqual(day["status"], "unknown")
        self.assertIn("魔方咖啡馆到学生文化中心", day["reason"])
        self.assertFalse(day.get("suggestion"))

    def test_cannot_extend_availability(self):
        self.req["availability"][0][2] = "19:54"
        day = self.today()
        self.assertEqual(day["status"], "blocked")
        self.assertFalse(day.get("suggestion"))

    def test_morning_window_gone(self):
        self.ctx.planner_now = FIXED_NOW.replace(hour=11)
        day = self.today()
        self.assertEqual(day["status"], "blocked")
        self.assertEqual(day["suggestion"]["at"], "21:30")

