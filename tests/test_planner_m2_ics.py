from __future__ import annotations

import unittest

from notice_app.planner.ics import parse_ics
from notice_app.planner.input import ValidationError
from notice_app.planner.timetable import expand_timetable
from notice_app.planner import timeutil as tm


def _window(day="2026-12-28", days=7):
    start = tm.local_day_start(tm.parse_local_date(day))
    return start, start + days * 1440


class TestICSParser(unittest.TestCase):
    def test_single_event_utc_tzid_duration_fold_and_text_escaping(self):
        text = "\r\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "BEGIN:VEVENT",
                "UID:single-1",
                "SUMMARY:高数\\,A班",
                "DTSTART:20261228T110000Z",  # 19:00 Asia/Shanghai
                "DURATION:PT1H30M",
                "LOCATION:一教\\,101",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:single-2",
                "SUMMARY:被折行的标题",
                " 继续",
                "DTSTART;TZID=Asia/Shanghai:20261228T200000",
                "DTEND;TZID=Asia/Shanghai:20261228T203000",
                "END:VEVENT",
                "END:VCALENDAR",
            ]
        )
        result = parse_ics(text, window_start=_window()[0], window_end=_window()[1])
        self.assertEqual(result["counts"]["vevents"], 2)
        self.assertEqual(result["unsupported"], [])
        first, second = result["events"]
        self.assertEqual(first["title"], "高数,A班")
        self.assertEqual(first["location"], "一教,101")
        self.assertEqual(first["start"], "2026-12-28T19:00:00+08:00")
        self.assertEqual(first["end"], "2026-12-28T20:30:00+08:00")
        self.assertEqual(second["title"], "被折行的标题继续")
        self.assertEqual(second["start"], "2026-12-28T20:00:00+08:00")

    def test_weekly_rrule_count_byday_exdate_and_recurrence_override(self):
        lines = [
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            "UID:course-1",
            "SUMMARY:高数",
            "DTSTART;TZID=Asia/Shanghai:20261228T190000",
            "DTEND;TZID=Asia/Shanghai:20261228T203000",
            "LOCATION:一教101",
            "RRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=4",
            "EXDATE;TZID=Asia/Shanghai:20261230T190000",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "UID:course-1",
            "RECURRENCE-ID;TZID=Asia/Shanghai:20261228T190000",
            "SUMMARY:高数改到实验室",
            "DTSTART;TZID=Asia/Shanghai:20261228T200000",
            "DTEND;TZID=Asia/Shanghai:20261228T213000",
            "LOCATION:实验楼",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
        ws, we = _window(days=11)
        result = parse_ics("\n".join(lines), window_start=ws, window_end=we)
        self.assertEqual(result["unsupported"], [])
        self.assertEqual(result["cancelled_occurrences"], 1)
        starts = [(item["title"], item["start"], item["location"]) for item in result["events"]]
        self.assertEqual(
            starts,
            [
                ("高数改到实验室", "2026-12-28T20:00:00+08:00", "实验楼"),
                ("高数", "2027-01-04T19:00:00+08:00", "一教101"),
                ("高数", "2027-01-06T19:00:00+08:00", "一教101"),
            ],
        )

    def test_cancelled_override_and_cancelled_master(self):
        text = "\n".join(
            [
                "BEGIN:VEVENT",
                "UID:cancel-override",
                "SUMMARY:课",
                "DTSTART:20261228T110000Z",
                "DTEND:20261228T120000Z",
                "RRULE:FREQ=DAILY;COUNT=2",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:cancel-override",
                "RECURRENCE-ID:20261229T110000Z",
                "STATUS:CANCELLED",
                "DTSTART:20261229T110000Z",
                "DTEND:20261229T120000Z",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:cancelled-master",
                "SUMMARY:取消的课",
                "STATUS:CANCELLED",
                "DTSTART:20261228T130000Z",
                "DTEND:20261228T140000Z",
                "END:VEVENT",
            ]
        )
        ws, we = _window()
        result = parse_ics(text, window_start=ws, window_end=we)
        self.assertEqual([item["start"] for item in result["events"]], ["2026-12-28T19:00:00+08:00"])
        self.assertEqual(result["cancelled_occurrences"], 2)

    def test_duplicate_uid_and_occurrence_start_is_deduplicated(self):
        text = "\n".join(
            [
                "BEGIN:VEVENT",
                "UID:dup",
                "SUMMARY:第一份",
                "DTSTART:20261228T110000Z",
                "DTEND:20261228T120000Z",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:dup",
                "SUMMARY:第二份",
                "DTSTART:20261228T110000Z",
                "DTEND:20261228T130000Z",
                "END:VEVENT",
            ]
        )
        result = parse_ics(text, window_start=_window()[0], window_end=_window()[1])
        self.assertEqual(len(result["events"]), 1)
        self.assertEqual(result["duplicates_removed"], 1)
        self.assertEqual(result["events"][0]["title"], "第一份")

    def test_daily_interval_until_and_unsupported_items_are_pending(self):
        text = "\n".join(
            [
                "BEGIN:VEVENT",
                "UID:daily",
                "SUMMARY:每日",
                "DTSTART:20261228T110000Z",
                "DTEND:20261228T113000Z",
                "RRULE:FREQ=DAILY;INTERVAL=2;UNTIL=20270101T235959Z",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:monthly",
                "SUMMARY:月度不支持",
                "DTSTART:20261228T110000Z",
                "DTEND:20261228T113000Z",
                "RRULE:FREQ=MONTHLY;BYMONTHDAY=28",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:bad-tz",
                "SUMMARY:未知时区",
                "DTSTART;TZID=America/New_York:20261228T100000",
                "DTEND;TZID=America/New_York:20261228T110000",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:all-day",
                "SUMMARY:全天",
                "DTSTART;VALUE=DATE:20261228",
                "DTEND;VALUE=DATE:20261229",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:no-end",
                "SUMMARY:缺结束",
                "DTSTART:20261228T110000Z",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "SUMMARY:缺UID",
                "DTSTART:20261228T110000Z",
                "DTEND:20261228T120000Z",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:bad-rule",
                "SUMMARY:不支持的 BYSETPOS",
                "DTSTART:20261228T110000Z",
                "DTEND:20261228T120000Z",
                "RRULE:FREQ=WEEKLY;BYDAY=MO;BYSETPOS=1",
                "END:VEVENT",
            ]
        )
        ws, we = _window(days=7)
        result = parse_ics(text, window_start=ws, window_end=we)
        daily = [item for item in result["events"] if item["uid"] == "daily"]
        self.assertEqual(len(daily), 3)  # Dec 28 19:00, Dec 30 19:00, Jan 1 19:00
        reasons = {item["reason"] for item in result["unsupported"]}
        self.assertTrue(
            {"unsupported_rrule", "unsupported_tzid", "all_day", "missing_end", "missing_uid"}
            <= reasons
        )
        ids = {item["uid"] for item in result["events"]}
        self.assertEqual(ids, {"daily"})

    def test_empty_ics_is_safe(self):
        result = parse_ics("", window_start=_window()[0], window_end=_window()[1])
        self.assertEqual(result["events"], [])
        self.assertEqual(result["counts"]["occurrences_in_window"], 0)


class TestTimetable(unittest.TestCase):
    def setUp(self):
        self.now = tm.parse_aware_iso("2026-12-29T18:00:00+08:00")  # Tuesday

    def test_odd_even_weeks_and_term_start(self):
        raw = {
            "term_start": "2026-12-28",
            "weekly_classes": [
                {"id": "all-mon", "title": "周一全周", "weekday": 1, "start": "19:00", "end": "20:00", "weeks": "all"},
                {"id": "odd-tue", "title": "周二单周", "weekday": 2, "start": "19:00", "end": "20:00", "weeks": "odd"},
                {"id": "even-tue", "title": "周二双周", "weekday": 2, "start": "20:00", "end": "21:00", "weeks": "even"},
                {"id": "even-mon", "title": "周一双周", "weekday": 1, "start": "20:00", "end": "21:00", "weeks": "even"},
                {"id": "odd-mon", "title": "周一单周", "weekday": 1, "start": "21:00", "end": "22:00", "weeks": "odd"},
            ],
        }
        result = expand_timetable(raw, now=self.now)
        got = [(item["id"], item["start"][:16], item["end"][:16]) for item in result["busy"]]
        self.assertEqual(
            got,
            [
                ("timetable:odd-tue:2026-12-29", "2026-12-29T19:00", "2026-12-29T20:00"),
                ("timetable:all-mon:2027-01-04", "2027-01-04T19:00", "2027-01-04T20:00"),
                ("timetable:even-mon:2027-01-04", "2027-01-04T20:00", "2027-01-04T21:00"),
            ],
        )

    def test_exam_weeks_exceptions_cancel_override_add(self):
        raw = {
            "now": "2026-12-28T18:45:00+08:00",
            "available": [["2026-12-28", "19:00", "22:30"]],
            "tasks": [],
            "exam_weeks": ["2026-12-29"],
            "weekly_classes": [
                {"id": "keep", "title": "不避考试周", "weekday": 2, "start": "19:00", "end": "20:00", "skip_exam_weeks": False},
                {"id": "skip", "title": "避考试周", "weekday": 2, "start": "20:00", "end": "21:00", "skip_exam_weeks": True},
                {"id": "move", "title": "要改时", "weekday": 1, "start": "19:00", "end": "20:00"},
                {"id": "cancel", "title": "要停", "weekday": 1, "start": "20:00", "end": "21:00"},
            ],
            "timetable_exceptions": [
                {"kind": "override", "date": "2026-12-28", "rule_id": "move", "title": "改到教室", "start": "21:00", "end": "22:00", "location": "B102"},
                {"kind": "cancel", "date": "2026-12-28", "rule_id": "cancel"},
                {"kind": "add", "date": "2026-12-31", "id": "makeup", "title": "调休补课", "start": "19:00", "end": "20:30", "location": "C201"},
            ],
        }
        now = tm.parse_aware_iso(raw["now"])
        result = expand_timetable(raw, now=now)
        got = [(item["title"], item["start"][:16], item["end"][:16], item["location"]) for item in result["busy"]]
        self.assertEqual(
            got,
            [
                ("改到教室", "2026-12-28T21:00", "2026-12-28T22:00", "B102"),
                ("不避考试周", "2026-12-29T19:00", "2026-12-29T20:00", None),
                ("调休补课", "2026-12-31T19:00", "2026-12-31T20:30", "C201"),
            ],
        )
        self.assertEqual(result["report"]["cancelled"], 1)
        self.assertEqual(result["report"]["overrides"], 1)
        self.assertEqual(result["report"]["added"], 1)

    def test_validation_errors_locatable(self):
        bad = {
            "weekly_classes": [
                {"id": "x", "weekday": 8, "start": "19:00", "end": "20:00", "weeks": "odd"},
                {"id": "x", "weekday": 1, "start": "19:00", "end": "20:00"},
            ],
            "timetable_exceptions": [{"kind": "cancel", "date": "2026-12-28", "rule_id": "missing"}],
        }
        with self.assertRaises(ValidationError) as caught:
            expand_timetable(bad, now=self.now)
        fields = {item["field"] for item in caught.exception.errors}
        self.assertTrue(any(field.startswith("weekly_classes") for field in fields))
        self.assertTrue(any(field.startswith("timetable_exceptions") for field in fields))


if __name__ == "__main__":
    unittest.main()
