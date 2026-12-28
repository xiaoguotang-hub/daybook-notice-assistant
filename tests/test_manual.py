from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from notice_app.manual import parse_manual_text
from tests.helpers import FakeDeepSeek

CN = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 24, 21, 30, tzinfo=CN)


def _entry(**overrides):
    entry = {
        "category": "must_do",
        "title": "交实验报告",
        "action": "把实验报告发给老师",
        "steps": ["导出 PDF", "发送邮件"],
        "deadline": {
            "raw": "周五下午5点前",
            "local": "2026-12-25T17:00:00+08:00",
            "precision": "datetime",
        },
        "event_start": None,
        "relevance_reason": "",
        "confidence": 0.94,
        "evidence": [],
        "uncertainties": [],
    }
    entry.update(overrides)
    return entry


class TestManualEntry(unittest.TestCase):
    def test_natural_language_deadline_becomes_validated_task(self):
        seen = {}

        def builder(payload, call):
            seen.update(payload)
            return [_entry()]

        result = parse_manual_text(
            "周五下午5点前交实验报告", now=NOW, extractor=FakeDeepSeek(builder)
        )
        self.assertFalse(result.fallback)
        self.assertEqual(len(result.tasks), 1)
        task = result.tasks[0]
        self.assertEqual(task.status, "must_do")
        self.assertEqual(task.title, "交实验报告")
        self.assertEqual(task.deadline.at, "2026-12-25T17:00:00+08:00")
        self.assertEqual(task.steps, ["导出 PDF", "发送邮件"])
        self.assertTrue(task.evidence[0].verified)
        self.assertEqual(task.evidence[0].quote, "周五下午5点前交实验报告")
        self.assertEqual(task.evidence[0].platform, "manual")
        self.assertEqual(task.relevance_reason, "用户手动录入")
        self.assertEqual(seen["text"], "周五下午5点前交实验报告")
        self.assertEqual(seen["weekday"], "星期四")
        self.assertEqual(seen["now"], "2026-12-24T21:30:00+08:00")

    def test_multiple_events_are_split_and_undated_item_needs_review(self):
        def builder(payload, call):
            return [
                _entry(
                    category="event", title="组会", action="参加组会",
                    deadline=None,
                    event_start={
                        "raw": "明天上午10点", "local": "2026-12-25T10:00:00+08:00",
                        "precision": "datetime",
                    },
                ),
                _entry(
                    category="maybe", title="买洗发水", action="去超市买洗发水",
                    deadline=None, event_start=None, steps=[], confidence=0.7,
                ),
            ]

        result = parse_manual_text(
            "明天上午10点开组会；还要买洗发水", now=NOW, extractor=FakeDeepSeek(builder)
        )
        self.assertEqual(len(result.tasks), 2)
        by_title = {task.title: task for task in result.tasks}
        self.assertEqual(by_title["组会"].status, "event")
        self.assertEqual(by_title["买洗发水"].status, "needs_review")
        self.assertFalse(by_title["买洗发水"].deadline)
        self.assertTrue(any("明确时间" in text for text in by_title["买洗发水"].uncertainties))

    def test_no_time_category_must_do_is_kept_for_review_not_dropped(self):
        def builder(payload, call):
            return [_entry(deadline=None)]

        result = parse_manual_text("交实验报告", now=NOW, extractor=FakeDeepSeek(builder))
        self.assertEqual(result.tasks[0].status, "needs_review")
        self.assertIn("deadline_missing", result.tasks[0].review_flags)
        self.assertTrue(result.tasks[0].evidence[0].verified)

    def test_model_failure_still_saves_original_text_as_needs_review(self):
        class Broken:
            def complete(self, system_prompt, user_prompt):
                raise RuntimeError("network down")

        result = parse_manual_text("整理自己的值班时间", now=NOW, extractor=Broken())
        self.assertTrue(result.fallback)
        self.assertEqual(len(result.tasks), 1)
        self.assertEqual(result.tasks[0].status, "needs_review")
        self.assertEqual(result.tasks[0].action, "整理自己的值班时间")
        self.assertEqual(result.tasks[0].evidence[0].quote, "整理自己的值班时间")
        self.assertTrue(result.warnings)

    def test_weekly_recurrence_is_normalized_and_attached_to_next_occurrence(self):
        def builder(payload, call):
            return [_entry(
                category="event",
                title="值班",
                action="每周三 20:00 值班",
                deadline=None,
                event_start={
                    "raw": "每周三 20:00",
                    "local": "2026-12-30T20:00:00+08:00",
                    "precision": "datetime",
                },
                recurrence={
                    "freq": "weekly",
                    "weekday": 3,
                    "time": "20:00",
                    "precision": "datetime",
                    "raw": "每周三 20:00",
                },
            )]

        result = parse_manual_text(
            "每周三 20:00 值班", now=NOW, extractor=FakeDeepSeek(builder)
        )
        task = result.tasks[0]
        self.assertEqual(task.status, "event")
        self.assertEqual(task.event_start.at, "2026-12-30T20:00:00+08:00")
        self.assertEqual(task.recurrence["freq"], "weekly")
        self.assertEqual(task.recurrence["weekday"], 3)
        self.assertEqual(task.recurrence["series_id"], task.id)
        self.assertEqual(result.warnings, [])

    def test_invalid_recurrence_is_ignored_with_warning(self):
        def builder(payload, call):
            return [_entry(recurrence={"freq": "weekly", "weekday": 9})]

        result = parse_manual_text(
            "周五下午5点前交实验报告", now=NOW, extractor=FakeDeepSeek(builder)
        )
        self.assertIsNone(result.tasks[0].recurrence)
        self.assertTrue(any("重复规律" in warning for warning in result.warnings))


if __name__ == "__main__":
    unittest.main()
