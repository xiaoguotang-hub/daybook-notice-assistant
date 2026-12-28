"""Timetable PDF parser and exact-week timetable expansion tests."""
from __future__ import annotations

import base64
import os
import unittest
from datetime import datetime
from pathlib import Path

from notice_app.planner import timetable
from notice_app.planner import timetable_pdf
from notice_app.planner.input import ValidationError
from notice_app.store import SHANGHAI
from tests import test_planner_m2_service as fixture



class TimetablePdfParserTests(unittest.TestCase):
    def test_week_notation_covers_ranges_lists_and_parity(self):
        self.assertEqual(timetable_pdf._parse_weeks("1~16周"), list(range(1, 17)))
        self.assertEqual(
            timetable_pdf._parse_weeks("10~12(双),13~17周"),
            [10, 12, 13, 14, 15, 16, 17],
        )
        self.assertEqual(
            timetable_pdf._parse_weeks("1~4,6~8(双),9~16周"),
            [1, 2, 3, 4, 6, 8, 9, 10, 11, 12, 13, 14, 15, 16],
        )
        self.assertEqual(timetable_pdf._parse_weeks("5~7(单)周"), [5, 7])
        self.assertEqual(timetable_pdf._parse_weeks("7,14周"), [7, 14])
        self.assertEqual(timetable_pdf._parse_weeks("4周"), [4])
        with self.assertRaises(ValueError):
            timetable_pdf._parse_weeks("0周")

    def test_blocks_skip_each_courses_roster_and_detect_smaller_next_title(self):
        lines = [
            {"text": "Matlab程序设计 01", "size": 5.5},
            {"text": "(10~17周) (1-2节) 综合教学2", "size": 5.5},
            {"text": "号楼 B406* 示例教师甲(教授)", "size": 5.5},
            {"text": "示例班A;示例学院甲(示例班);示例班B", "size": 4.5},
            {"text": "(示例班);示例班B", "size": 4.5},
            {"text": "马克思主义基本原理 50", "size": 3.5},
            {"text": "(1~12周) (3-4节) 建筑艺术馆 建218* 示例教师丙(副", "size": 3.5},
            {"text": "教授)", "size": 3.5},
            {"text": "示例班A;示例班C/02;示例班D", "size": 2.5},
            {"text": "示例学院甲(示例班);示例班B", "size": 2.5},
            {"text": "计算方法 01", "size": 5.5},
            {"text": "(4周) (5-6节) 综合教学1号楼", "size": 5.5},
            {"text": "综316* 示例教师乙(教授)", "size": 5.5},
            {"text": "示例班A;示例学院甲(示例班);示例班B", "size": 4.5},
        ]
        groups = timetable_pdf._blocks_from_lines(lines)
        self.assertEqual(
            [title for title, _ in groups],
            ["Matlab程序设计 01", "马克思主义基本原理 50", "计算方法 01"],
        )
        self.assertEqual([len(offerings) for _, offerings in groups], [1, 1, 1])
        first = timetable_pdf._parse_offering(groups[0][1][0])
        self.assertEqual(first["weeks"], list(range(10, 18)))
        self.assertEqual((first["period_start"], first["period_end"]), (1, 2))
        self.assertEqual(first["teacher"], "示例教师甲")
        self.assertEqual(first["location"], "综合教学2号楼 B406*")
        second = timetable_pdf._parse_offering(groups[1][1][0])
        self.assertEqual(second["weeks"], list(range(1, 13)))
        self.assertEqual(second["location"], "建筑艺术馆 建218*")
        self.assertEqual(second["teacher_title"], "副教授")

    def test_upload_validation_errors_are_clear(self):
        with self.assertRaises(timetable_pdf.TimetablePdfError):
            timetable_pdf.parse_timetable_upload({"data": "@@not-base64@@"})
        with self.assertRaises(timetable_pdf.TimetablePdfError):
            timetable_pdf.parse_timetable_upload({"data": base64.b64encode(b"hello").decode()})
        with self.assertRaises(timetable_pdf.TimetablePdfError):
            timetable_pdf.parse_timetable_upload({})

class TimetableWeekListTests(unittest.TestCase):
    @staticmethod
    def _now():
        return int(datetime(2026, 8, 30, 12, tzinfo=SHANGHAI).timestamp()) // 60

    def test_week_list_expands_only_exact_weeks_and_keeps_clock(self):
        raw = {
            "term_start": "2026-08-31",
            "weekly_classes": [{
                "id": "x", "title": "测试", "weekday": 1,
                "start": "08:00", "end": "09:35", "weeks": "all",
                "week_list": [1, 3],
            }],
        }
        result = timetable.expand_timetable(raw, now=self._now(), days=35)
        self.assertEqual(
            [(b["start"][:10], b["end"][11:16]) for b in result["busy"]],
            [("2026-08-31", "09:35"), ("2026-09-14", "09:35")],
        )
        self.assertEqual(result["report"]["warnings"], [])

    def test_week_list_requires_term_start_and_validates_values(self):
        with self.assertRaises(ValidationError) as context:
            timetable.expand_timetable({"weekly_classes": [{
                "id": "x", "title": "t", "weekday": 1, "start": "08:00", "end": "09:35",
                "week_list": [2],
            }]}, now=self._now())
        self.assertIn("term_start", str(context.exception.errors))
        with self.assertRaises(ValidationError) as context:
            timetable.expand_timetable({"term_start": "2026-08-31", "weekly_classes": [{
                "id": "x", "title": "t", "weekday": 1, "start": "08:00", "end": "09:35",
                "week_list": [1, "bad"],
            }]}, now=self._now())
        self.assertIn("week_list", str(context.exception.errors))

    def test_pdf_same_id_week_change_from_1_2_to_1_3_occupies_week_three(self):
        # #12: a re-imported PDF keeps the same rule id for a week-only change.
        # The updated week_list must reserve the third Monday (2026-09-14).
        base = {
            "id": "pdf-same-id", "title": "高等数学 A", "weekday": 1,
            "start": "08:00", "end": "09:35", "weeks": "all",
        }
        old = timetable.expand_timetable(
            {"term_start": "2026-08-31", "weekly_classes": [{**base, "week_list": [1, 2]}]},
            now=self._now(), days=28,
        )
        new = timetable.expand_timetable(
            {"term_start": "2026-08-31", "weekly_classes": [{**base, "week_list": [1, 2, 3]}]},
            now=self._now(), days=28,
        )
        old_days = [block["start"][:10] for block in old["busy"]]
        new_days = [block["start"][:10] for block in new["busy"]]
        self.assertEqual(old_days, ["2026-08-31", "2026-09-07"])
        self.assertEqual(new_days, ["2026-08-31", "2026-09-07", "2026-09-14"])
        self.assertTrue(all(block["id"].startswith("timetable:pdf-same-id:") for block in new["busy"]))
        self.assertEqual(new["report"]["warnings"], [])


class TimetablePdfHttpTests(unittest.TestCase):
    setUp = fixture.M2ServiceTest.setUp
    tearDown = fixture.M2ServiceTest.tearDown
    request = fixture.M2ServiceTest.request

    def test_planner_preview_http_uses_exact_week_list(self):
        status, ctx = self.request("GET", "/api/planner/context?days=7")
        self.assertEqual(status, 200, ctx)
        payload = {
            "mode": "real", "input_revision": ctx["input_revision"], "request_id": "pdf-week-list-http",
            "term_start": "2026-08-31",
            "weekly_classes": [
                {"id": "week18", "title": "第18周固定课", "weekday": 1, "start": "07:00", "end": "08:00",
                 "weeks": "all", "week_list": [18], "location": "", "resources": []},
                {"id": "week17", "title": "第17周固定课", "weekday": 1, "start": "06:00", "end": "06:30",
                 "weeks": "all", "week_list": [17], "location": "", "resources": []},
            ],
        }
        status, result = self.request("POST", "/api/planner/preview", payload)
        self.assertEqual(status, 200, result)
        titles = [item["title"] for item in result.get("busy", [])]
        self.assertIn("第18周固定课", titles)
        self.assertNotIn("第17周固定课", titles)

    def test_oversize_pdf_upload_returns_readable_413_without_writing(self):
        before = [dict(task) for task in self.store.list_tasks()]
        # Existing route-specific limit is 8MB.  A bounded drain lets urllib
        # read the structured 413 instead of getting ConnectionAborted.
        status, result = self.request(
            "POST", "/api/planner/timetable/pdf", {"data": "A" * (8 * 1024 * 1024 + 500)}
        )
        self.assertEqual(status, 413)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "请求体过大")
        self.assertEqual([dict(task) for task in self.store.list_tasks()], before)

if __name__ == "__main__":
    unittest.main()
