from __future__ import annotations

import unittest
from datetime import datetime

from notice_app.insights import build_capacity, find_habit_suggestions
from notice_app.store import SHANGHAI

NOW = datetime(2026, 12, 24, 21, 30, tzinfo=SHANGHAI)


def _point(at: str, precision: str = "datetime"):
    return {"raw": at, "at": at, "precision": precision}


def _task(task_id, title="事项", *, deadline=None, event=None, status="must_do",
          user_status="open", manual=False, recurrence=None, created="2026-12-24T20:00:00+08:00"):
    return {
        "id": task_id,
        "title": title,
        "deadline": _point(deadline) if deadline else None,
        "event_start": _point(event) if event else None,
        "display_status": status,
        "ai_category": "event" if status == "event" else "must_do",
        "user_status": user_status,
        "evidence": [{"platform": "manual"}] if manual else [{"platform": "wechat"}],
        "recurrence": recurrence,
        "created_at": created,
    }


def _prep(task_id, title, minutes, template="exam", *, anchor=None, plan=None, deadline=None):
    task = _task(task_id, title=title, deadline=deadline)
    task["prep_for"] = {
        "event_id": "ev_" + task_id,
        "template_id": template,
        "event_label": "考试",
        "estimated_minutes": minutes,
    }
    task["plan"] = plan or {}
    if anchor:
        task["recurrence"] = {
            "freq": "daily", "time": None, "precision": "date", "raw": "每天",
            "series_id": task_id, "anchor_date": anchor, "independent": True,
        }
    return task


class TestCapacity(unittest.TestCase):
    def test_forecast_starts_tomorrow_and_today_advice_does_not_say_prepone(self):
        tasks = [_task(f"today{i}", deadline=f"2026-12-24T1{i}:00:00+08:00") for i in range(1, 4)]
        days = build_capacity(tasks, NOW)
        self.assertEqual(days[0]["date"], "2026-12-24")
        self.assertTrue(days[0]["overloaded"])
        self.assertIn("今天安排了", days[0]["advice"])
        self.assertNotIn("提前安排", days[0]["advice"])
        forecast = build_capacity(tasks, NOW, start_offset=1)
        self.assertEqual(len(forecast), 7)
        self.assertEqual(forecast[0]["date"], "2026-12-25")
        self.assertEqual(forecast[-1]["date"], "2026-12-31")
        self.assertTrue(all(not day["is_today"] for day in forecast))
        self.assertEqual({day["weekday_label"] for day in forecast}, {"周五", "周六", "周日", "周一", "周二", "周三", "周四"})

    def test_linked_prep_deadlines_are_not_counted_as_official_deadlines(self):
        tasks = []
        for i, (minutes, template) in enumerate(((180, "exam"), (45, "tutoring"), (60, "interview"))):
            task = _task(f"prep{i}", deadline=f"2026-12-24T1{i}:00:00+08:00")
            task["prep_for"] = {
                "event_id": f"ev{i}", "template_id": template,
                "event_label": "考试", "estimated_minutes": minutes,
            }
            tasks.append(task)
        day = build_capacity(tasks, NOW)[0]
        self.assertEqual(day["deadline_count"], 0)
        self.assertEqual(day["official_count"], 0)
        # An old copied deadline is ignored, but the 285 unscheduled minutes
        # are still visible as pending estimates instead of disappearing.
        self.assertEqual(day["prep_count"], 3)
        self.assertEqual(day["pending_minutes"], 285)
        self.assertEqual(day["scheduled_minutes"], 0)
        self.assertEqual(day["fixed_minutes"], 0)
        self.assertEqual(day["used_minutes"], 285)
        self.assertEqual(day["remaining_minutes"], 195)
        self.assertEqual(day["level"], 3)
        self.assertEqual(day["weather"], "暴雨预警")
        self.assertTrue(day["overloaded"])
        self.assertEqual({item["id"] for item in day["items"]}, {"prep0", "prep1", "prep2"})
        self.assertTrue(all(item["kinds"] == ["prep"] for item in day["items"]))
        self.assertEqual(sorted(item["minutes"] for item in day["items"]), [45, 60, 180])

    def test_daily_prep_occurrence_counts_on_its_anchor_date(self):
        task = _task("daily_prep", title="每日复习", status="must_do")
        task["prep_for"] = {"event_id": "exam", "template_id": "exam", "event_label": "考试"}
        task["recurrence"] = {
            "freq": "daily", "time": None, "precision": "date", "raw": "每天",
            "series_id": "daily_prep", "anchor_date": "2026-12-27", "independent": True,
        }
        days = build_capacity([task], NOW)
        self.assertEqual(days[2]["prep_count"], 0)
        self.assertEqual(days[2]["pending_minutes"], 0)
        self.assertEqual(days[3]["date"], "2026-12-27")
        self.assertEqual(days[3]["prep_count"], 1)
        self.assertEqual(days[3]["daily_prep_count"], 1)
        self.assertEqual(days[3]["deadline_count"], 0)
        self.assertEqual(days[3]["plan_count"], 0)
        self.assertEqual(days[3]["pending_minutes"], 180)
        self.assertEqual(days[3]["scheduled_minutes"], 0)
        self.assertEqual(days[3]["remaining_minutes"], 300)
        self.assertEqual(days[3]["level"], 2)
        self.assertEqual(days[3]["weather"], "小雨")
        self.assertEqual(days[3]["items"][0]["kinds"], ["prep"])
        self.assertEqual(days[3]["items"][0]["recurrence"]["anchor_date"], "2026-12-27")
        self.assertEqual(days[3]["items"][0]["minutes"], 180)
        self.assertEqual(days[3]["items"][0]["minutes_kind"], "pending")
        self.assertFalse(days[3]["items"][0]["duration_unknown"])
        forecast = build_capacity([task], NOW, start_offset=1)
        self.assertEqual([day["prep_count"] for day in forecast], [0, 0, 1, 0, 0, 0, 0])
        self.assertEqual([day["pending_minutes"] for day in forecast], [0, 0, 180, 0, 0, 0, 0])

    def test_unanchored_prep_tasks_show_285_pending_minutes_not_empty(self):
        tasks = [
            _prep("exam_prep", "考试复习", 180, "exam"),
            _prep("tutor_prep", "家教备课", 45, "tutoring"),
            _prep("interview_prep", "面试准备", 60, "interview"),
            _prep("done_prep", "已完成准备", 300, "exam"),
            _prep("dismissed_prep", "已忽略准备", 300, "exam"),
        ]
        tasks[3]["user_status"] = "done"
        tasks[4]["user_status"] = "dismissed"
        day = build_capacity(tasks, NOW)[0]
        self.assertEqual(day["pending_minutes"], 285)
        self.assertEqual(day["scheduled_minutes"], 0)
        self.assertEqual(day["fixed_minutes"], 0)
        self.assertEqual(day["used_minutes"], 285)
        self.assertEqual(day["budget_minutes"], 480)
        self.assertEqual(day["remaining_minutes"], 195)
        self.assertEqual(day["over_minutes"], 0)
        self.assertFalse(day["remaining_is_upper_bound"])
        self.assertEqual(day["unknown_duration_count"], 0)
        self.assertEqual(day["prep_count"], 3)
        self.assertEqual(day["daily_prep_count"], 0)
        self.assertEqual(day["deadline_count"], 0)
        self.assertEqual(day["official_count"], 0)
        self.assertEqual(day["level"], 3)
        self.assertEqual(day["weather"], "暴雨预警")
        self.assertTrue(day["overloaded"])
        self.assertIn("待安排估时 285 分钟", day["advice"])
        self.assertEqual({item["id"] for item in day["items"]},
                         {"exam_prep", "tutor_prep", "interview_prep"})
        self.assertEqual(sum(item["minutes"] for item in day["items"]), 285)
        for item in day["items"]:
            self.assertEqual(item["kinds"], ["prep"])
            self.assertEqual(item["minutes_kind"], "pending")
            self.assertIsNone(item["deadline"])
            self.assertIsNone(item["event_start"])

        # The 285 minutes belong to today, not to any future forecast day.
        forecast = build_capacity(tasks, NOW, start_offset=1)
        self.assertEqual([d["pending_minutes"] for d in forecast], [0, 0, 0, 0, 0, 0, 0])
        self.assertEqual([d["weather"] for d in forecast], ["晴"] * 7)

    def test_prep_with_any_personal_plan_is_scheduled_not_pending(self):
        # Two unfinished segments on the same day are summed, but the task is
        # counted once for the day (no double count by segment or by estimate).
        plan_same_day = {
            "at": "2026-12-24T19:00:00+08:00", "minutes": 180,
            "segments": [
                {"at": "2026-12-24T19:00:00+08:00", "minutes": 60},
                {"at": "2026-12-24T20:30:00+08:00", "minutes": 120},
            ],
        }
        same = build_capacity(
            [_prep("same", "今天已安排", 180, anchor="2026-12-24", plan=plan_same_day)], NOW,
        )[0]
        self.assertEqual(same["pending_minutes"], 0)
        self.assertEqual(same["prep_count"], 0)
        self.assertEqual(same["scheduled_minutes"], 180)
        self.assertEqual(same["plan_count"], 1)
        self.assertEqual(len(same["items"]), 1)
        self.assertEqual(same["items"][0]["kinds"], ["plan"])
        self.assertEqual(same["items"][0]["minutes"], 180)
        self.assertEqual(same["items"][0]["minutes_kind"], "scheduled")
        self.assertEqual(same["used_minutes"], 180)

        # A plan placed on another day turns the task into scheduled work
        # there; its anchor day must not also report the template estimate.
        plan_other_day = {
            "at": "2026-12-25T19:00:00+08:00", "minutes": 180,
            "segments": [{"at": "2026-12-25T19:00:00+08:00", "minutes": 180}],
        }
        days = build_capacity(
            [_prep("other", "明天才安排", 180, anchor="2026-12-24", plan=plan_other_day)], NOW,
        )
        self.assertEqual(days[0]["pending_minutes"], 0)
        self.assertEqual(days[0]["prep_count"], 0)
        self.assertEqual(days[0]["items"], [])
        self.assertEqual(days[1]["pending_minutes"], 0)
        self.assertEqual(days[1]["prep_count"], 0)
        self.assertEqual(days[1]["scheduled_minutes"], 180)
        self.assertEqual(days[1]["items"][0]["kinds"], ["plan"])
        self.assertEqual(days[1]["scheduled_minutes"] + days[0]["pending_minutes"], 180)

        # Tomorrow's anchored estimate appears only tomorrow and stays pending.
        tomorrow = build_capacity([_prep("tomorrow", "明天准备", 60, anchor="2026-12-25")], NOW)
        self.assertEqual(tomorrow[0]["pending_minutes"], 0)
        self.assertEqual(tomorrow[1]["pending_minutes"], 60)
        self.assertEqual(tomorrow[1]["prep_count"], 1)
        self.assertEqual(tomorrow[1]["items"][0]["kinds"], ["prep"])

    def test_unknown_durations_are_labelled_not_invented(self):
        tasks = [
            _task("event_today", "日程", status="event", event="2026-12-24T20:00:00+08:00"),
            _task("deadline_today", "截止事项", deadline="2026-12-24T17:00:00+08:00"),
            _task("known_fixed", "有确认时长的日程", status="event", event="2026-12-25T09:00:00+08:00"),
            _task("planned_due", "已安排的计划", deadline="2026-12-24T18:00:00+08:00"),
        ]
        tasks[2]["duration_minutes"] = 90
        tasks[3]["plan"] = {
            "at": "2026-12-24T16:00:00+08:00", "minutes": 60,
            "segments": [{"at": "2026-12-24T16:00:00+08:00", "minutes": 60}],
        }
        days = build_capacity(tasks, NOW)
        today = days[0]
        event = next(item for item in today["items"] if item["id"] == "event_today")
        deadline = next(item for item in today["items"] if item["id"] == "deadline_today")
        planned = next(item for item in today["items"] if item["id"] == "planned_due")
        self.assertEqual(event["kinds"], ["event"])
        self.assertEqual(event["minutes"], 0)
        self.assertIsNone(event["minutes_kind"])
        self.assertTrue(event["duration_unknown"])
        self.assertEqual(deadline["kinds"], ["deadline"])
        self.assertEqual(deadline["minutes"], 0)
        self.assertTrue(deadline["duration_unknown"])
        self.assertEqual(planned["kinds"], ["plan"])
        self.assertEqual(planned["minutes"], 60)
        self.assertEqual(planned["minutes_kind"], "scheduled")
        self.assertFalse(planned["duration_unknown"])
        self.assertEqual(today["fixed_minutes"], 0)
        self.assertEqual(today["fixed_unknown_count"], 1)
        self.assertEqual(today["deadline_unknown_count"], 1)
        self.assertEqual(today["unknown_duration_count"], 2)
        self.assertEqual(today["scheduled_minutes"], 60)
        self.assertEqual(today["pending_minutes"], 0)
        self.assertEqual(today["used_minutes"], 60)
        self.assertEqual(today["remaining_minutes"], 420)
        self.assertTrue(today["remaining_is_upper_bound"])
        # Unknown durations still count as one item for the old severity; no
        # minutes were invented from the 17:00/20:00 clock times.
        self.assertEqual(today["official_count"], 2)
        self.assertEqual(today["deadline_count"], 1)
        self.assertEqual(today["event_count"], 1)
        self.assertEqual(today["plan_count"], 1)
        # 1 unknown event + 1 unknown deadline + 1 planned task = the legacy
        # three-item severity; the 60 known plan minutes alone would be 多云.
        self.assertEqual(today["weather"], "暴雨预警")

        tomorrow = days[1]
        fixed = tomorrow["items"][0]
        self.assertEqual(tomorrow["fixed_minutes"], 90)
        self.assertEqual(tomorrow["fixed_unknown_count"], 0)
        self.assertEqual(tomorrow["unknown_duration_count"], 0)
        self.assertEqual(tomorrow["used_minutes"], 90)
        self.assertEqual(tomorrow["remaining_minutes"], 390)
        self.assertFalse(tomorrow["remaining_is_upper_bound"])
        self.assertEqual(fixed["minutes"], 90)
        self.assertEqual(fixed["minutes_kind"], "fixed")

    def test_day_budget_can_be_supplied_and_excess_is_reported(self):
        tasks = [
            _prep("exam_prep", "考试复习", 180, "exam"),
            _prep("tutor_prep", "家教备课", 45, "tutoring"),
            _prep("interview_prep", "面试准备", 60, "interview"),
        ]
        tight = build_capacity(tasks, NOW, day_budget_minutes=240)[0]
        self.assertEqual(tight["budget_minutes"], 240)
        self.assertEqual(tight["used_minutes"], 285)
        self.assertEqual(tight["remaining_minutes"], 0)
        self.assertEqual(tight["over_minutes"], 45)
        self.assertEqual(tight["level"], 4)
        self.assertEqual(tight["weather"], "大暴雨预警")
        roomy = build_capacity(tasks, NOW, day_budget_minutes=600)[0]
        self.assertEqual(roomy["remaining_minutes"], 315)
        self.assertEqual(roomy["over_minutes"], 0)
        self.assertEqual(roomy["level"], 3)  # legacy per-item severity still applies
        single = build_capacity([_prep("only", "单项", 100)], NOW, day_budget_minutes=600)[0]
        self.assertEqual(single["remaining_minutes"], 500)
        self.assertEqual(single["level"], 1)
        self.assertEqual(single["weather"], "多云")

    def test_three_deadlines_make_a_storm_warning_and_ignored_kinds_excluded(self):
        tasks = [
            _task("a", deadline="2026-12-30T17:00:00+08:00"),
            _task("b", deadline="2026-12-30T18:00:00+08:00"),
            _task("c", deadline="2026-12-30T19:00:00+08:00"),
            _task("d", status="must_do", user_status="done", deadline="2026-12-30T20:00:00+08:00"),
            _task("e", status="needs_review", deadline="2026-12-30T21:00:00+08:00"),
            _task("f", deadline="2027-01-05T17:00:00+08:00"),
            _task("g", status="event", event="2026-12-25T09:00:00+08:00"),
        ]
        days = build_capacity(tasks, NOW)
        self.assertEqual(len(days), 7)
        self.assertEqual(days[0]["date"], "2026-12-24")
        self.assertEqual(days[0]["weekday_label"], "周四")
        self.assertTrue(days[0]["is_today"])
        wed = next(day for day in days if day["date"] == "2026-12-30")
        self.assertEqual(wed["deadline_count"], 3)
        self.assertEqual(wed["level"], 3)
        self.assertEqual(wed["weather"], "暴雨预警")
        self.assertTrue(wed["overloaded"])
        self.assertIn("周三太挤了", wed["advice"])
        self.assertEqual({item["id"] for item in wed["items"]}, {"a", "b", "c"})
        self.assertTrue(all(item["kinds"] == ["deadline"] for item in wed["items"]))
        self.assertEqual(days[1]["event_count"], 1)
        self.assertEqual(days[1]["level"], 1)
        self.assertFalse(days[1]["overloaded"])

    def test_event_and_deadline_counts(self):
        tasks = [
            _task("both", deadline="2026-12-26T17:00:00+08:00", event="2026-12-26T20:00:00+08:00"),
            _task("e", status="event", event="2026-12-26T19:00:00+08:00"),
        ]
        day = next(d for d in build_capacity(tasks, NOW) if d["date"] == "2026-12-26")
        self.assertEqual(day["deadline_count"], 1)
        self.assertEqual(day["event_count"], 2)
        self.assertEqual(day["level"], 3)
        self.assertEqual(day["weather"], "暴雨预警")
        both = next(item for item in day["items"] if item["id"] == "both")
        self.assertEqual(set(both["kinds"]), {"deadline", "event"})


class TestHabitSuggestions(unittest.TestCase):
    def test_two_manual_same_title_same_weekday_suggest_weekly_rule(self):
        tasks = [
            _task("old", "值班", status="event", event="2026-12-30T20:00:00+08:00", manual=True,
                  created="2026-12-24T20:00:00+08:00"),
            _task("new", "值班", status="event", event="2027-01-06T20:00:00+08:00", manual=True,
                  created="2026-12-24T20:05:00+08:00"),
        ]
        suggestions = find_habit_suggestions(tasks, set(), now=NOW)
        self.assertEqual(len(suggestions), 1)
        item = suggestions[0]
        self.assertEqual(item["weekday"], 3)
        self.assertEqual(item["weekday_label"], "周三")
        self.assertEqual(item["time"], "20:00")
        self.assertEqual(item["occurrences"], 2)
        self.assertEqual(item["task_id"], "new")
        self.assertIn("每周三 20:00", item["message"])
        self.assertEqual(len(find_habit_suggestions(tasks, {item["key"]}, now=NOW)), 0)
        self.assertEqual(len(find_habit_suggestions(tasks, set(), now=NOW)), 1)

    def test_recurring_or_nonmanual_or_single_is_not_suggested(self):
        recurring = {"freq": "weekly", "weekday": 3, "time": "20:00", "precision": "datetime", "raw": "每周三 20:00"}
        tasks = [
            _task("old", "值班", status="event", event="2026-12-30T20:00:00+08:00", manual=True),
            _task("new", "值班", status="event", event="2027-01-06T20:00:00+08:00", manual=True,
                  recurrence=recurring),
        ]
        self.assertEqual(find_habit_suggestions(tasks, set(), now=NOW), [])
        non_manual = [
            _task("old", "值班", status="event", event="2026-12-30T20:00:00+08:00"),
            _task("new", "值班", status="event", event="2027-01-06T20:00:00+08:00"),
        ]
        self.assertEqual(find_habit_suggestions(non_manual, set(), now=NOW), [])
        self.assertEqual(find_habit_suggestions([_task("only", "值班", status="event", event="2026-12-30T20:00:00+08:00", manual=True)], set(), now=NOW), [])

    def test_requires_two_distinct_dates_and_an_open_occurrence(self):
        same_date = [
            _task("a", "值班", status="event", event="2026-12-30T20:00:00+08:00", manual=True),
            _task("b", "值班", status="event", event="2026-12-30T20:00:00+08:00", manual=True),
        ]
        self.assertEqual(find_habit_suggestions(same_date, set(), now=NOW), [])
        all_done = [
            _task("a", "值班", status="event", event="2026-12-30T20:00:00+08:00", manual=True, user_status="done"),
            _task("b", "值班", status="event", event="2027-01-06T20:00:00+08:00", manual=True, user_status="done"),
        ]
        self.assertEqual(find_habit_suggestions(all_done, set(), now=NOW), [])


if __name__ == "__main__":
    unittest.main()
