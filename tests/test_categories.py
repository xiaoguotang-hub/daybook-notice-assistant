import unittest
from types import SimpleNamespace
from unittest.mock import patch
from tests import test_planner_api as fixture
from tests.test_planner_api import manual_task, point
from notice_app.categories import infer


class Categories(unittest.TestCase):
    base = fixture.PlannerServiceTest
    setUp, tearDown, seed, request = base.setUp, base.tearDown, base.seed, base.request

    def fixtures(self):
        self.seed([
            manual_task("A", "整理会议纪要", deadline=point("2027-01-03T17:30:00+08:00")),
            manual_task("B", "示例课程期末考试", status="event", event_start=point("2027-01-06T10:00:00+08:00")),
            manual_task("C", "材料力学考试 · 考前复习"),
            manual_task("D", "参加学院会议", status="event", event_start=point("2027-01-07T10:00:00+08:00")),
        ])

    def tasks(self):
        code, data = self.request("GET", "/api/state?light=1")
        self.assertEqual(code, 200)
        return {t["id"]:t for t in data["tasks"]}

    def test_campus_terms(self):
        for name, expected in (("书院团会","meeting"), ("专题组织生活会","meeting"),
                               ("团会纪要","work"),("交换项目面签","apply"),
                               ("材料力学考试 · 考前复习","review"),("家教备课","job")):
            self.assertEqual(infer({"title":name}), expected)

    def test_saved(self):
        self.fixtures()
        uri = "/api/tasks/A/preference"
        self.assertEqual(self.request("POST",uri,{"category":"job"})[0],200)
        self.assertEqual(self.request("POST",uri,{"starred":True})[0],200)
        self.store.save_manual_tasks([manual_task("A","重新整理会议纪要")])
        tasks = self.tasks()
        self.assertEqual([tasks[k]["category"] for k in "ABCD"],["job","exam","review","meeting"])
        self.assertTrue(tasks["A"]["starred"])
        self.assertEqual(self.request("POST",uri,{"category":""})[0],200)
        self.assertEqual(self.tasks()["A"]["category"],"work")
        self.assertEqual(self.request("POST",uri,{"starred":False})[0],200)
        self.assertFalse(self.tasks()["A"]["starred"])
        for bad in ({"starred":"1"},{"category":"bogus"},{"starred":1},{"category":[]},{}):
            self.assertEqual(self.request("POST",uri,bad)[0],400)

    def test_manual(self):
        result = SimpleNamespace(tasks=[manual_task("A","会议记录"),manual_task("B","参加考试")],usage={},warnings=[],fallback=False)
        with patch("notice_app.server.parse_manual_text",return_value=result):
            self.assertEqual(self.request("POST","/api/tasks/manual",{"text":"会议记录；参加考试"})[0],201)
            self.assertEqual(self.tasks()["A"]["category"],"work")
            self.assertEqual(self.tasks()["B"]["category"],"exam")
            self.assertEqual(self.request("POST","/api/tasks/manual",{"text":"会议记录；参加考试","category":"group"})[0],201)
            self.assertEqual(self.tasks()["B"]["category"],"group")

