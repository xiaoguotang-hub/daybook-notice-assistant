"""Regression tests for DEVELOPMENT_LOG #01 (exam prep after the exam) and #04
(tomorrow's daily prep pulled into today / seven-day demand underestimated).

Only temporary SQLite databases and the in-process test server are used.
"""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from notice_app import notice_changes
from notice_app.daily_instances import ensure_daily_occurrences
from notice_app.store import now_iso
from tests import test_planner_m2_service as fixture
from tests.test_planner_api import FIXED_NOW, manual_task, point


class ExamPrepBoundTests(unittest.TestCase):
    setUp = fixture.M2ServiceTest.setUp
    tearDown = fixture.M2ServiceTest.tearDown
    seed = fixture.M2ServiceTest.seed
    request = fixture.M2ServiceTest.request
    snapshot = fixture.M2ServiceTest.snapshot

    # ── helpers ───────────────────────────────────────────────────────────
    def prepare_exam(self, *, at="2026-12-27T15:00:00+08:00", precision="datetime"):
        self.seed([manual_task("exam", "期末考试", status="event",
                               event_start=point(at, precision=precision))])
        code, made = self.request("POST", "/api/tasks/exam/prepare", {"template": "exam"})
        self.assertEqual(code, 200, made)
        return made["task_id"]

    def context(self, days=7):
        code, data = self.request("GET", f"/api/planner/context?days={days}")
        self.assertEqual(code, 200, data)
        return data

    def preview(self, context, **overrides):
        payload = {
            "mode": "real",
            "input_revision": context["input_revision"],
            "availability": context["suggested_available"],
            "durations": {"exam": 120},
            "compare_candidates": True,
        }
        payload.update(overrides)
        code, data = self.request("POST", "/api/planner/preview", payload)
        self.assertEqual(code, 200, data)
        return data, payload

    def daily_prep(self, *, time=None, precision="date", raw="每天"):
        prep_id = self.prepare_exam(at="2027-01-06T23:59:59+08:00", precision="date")
        prep = self.store.get_task(prep_id)
        rule = {
            "freq": "daily", "time": time, "precision": precision, "raw": raw,
            "series_id": prep_id, "anchor_date": FIXED_NOW.date().isoformat(),
        }
        self.store.edit_task(
            prep_id, title=prep["title"], action=prep["action"], steps=prep["steps"],
            deadline=None, event_start=None, recurrence=rule,
            at=FIXED_NOW.isoformat(timespec="seconds"),
        )
        ensure_daily_occurrences(self.store, now=FIXED_NOW)
        series = sorted(
            [t for t in self.store.list_tasks() if (t.get("recurrence") or {}).get("independent")],
            key=lambda t: t["recurrence"]["anchor_date"],
        )
        return prep_id, series

    def reschedule_exam(self, at, precision="datetime"):
        exam = self.store.get_task("exam")
        self.store.edit_task(
            "exam", title=exam["title"], action=exam["action"], steps=exam["steps"],
            deadline=exam.get("deadline"), event_start=point(at, precision=precision),
            recurrence=exam.get("recurrence"),
            at=FIXED_NOW.isoformat(timespec="seconds"),
        )

    # ── #01: no official deadline, internal bound = event start ──────────
    def test_prep_keeps_no_official_deadline_but_uses_event_start_internally(self):
        prep_id = self.prepare_exam()
        task = self.store.get_task(prep_id)
        self.assertIsNone(task["deadline"])

        context = self.context()
        included = next(i for i in context["included_tasks"] if i["task_id"] == prep_id)
        self.assertIsNone(included["deadline"])
        self.assertTrue(included["deadline_ignored"])
        self.assertEqual(included["planning_horizon_end"], "2026-12-27T15:00:00+08:00")
        self.assertEqual(included["arrange_before"], "2026-12-27T15:00:00+08:00")
        self.assertFalse(included["arrange_before_date_only"])
        self.assertFalse(any(m["task_id"] == prep_id
                             for m in context["coverage"]["missing"]))
        self.assertEqual(included["estimate_minutes"], 180)

    def test_preview_never_schedules_prep_after_event_start(self):
        prep_id = self.prepare_exam()
        context = self.context()
        before = self.snapshot()
        preview, _ = self.preview(
            context, availability=[["2026-12-27", "19:00", "22:30"]],
            request_id="prep-after-exam",
        )
        self.assertEqual(before, self.snapshot(), "preview must remain read-only")
        self.assertEqual(preview["status"], "infeasible")
        self.assertEqual(preview["proposal"]["blocks"], [])
        self.assertEqual(preview["adoption"]["choices"], [])
        self.assertEqual(preview["tasks"][0]["task_id"], prep_id)
        self.assertEqual(preview["tasks"][0]["deadline"], "2026-12-27T15:00:00+08:00")
        self.assertIsNone(preview["tasks"][0]["release_at"])
        # missing minutes are shown, not just "排不下"
        self.assertEqual(preview["shortfall_minutes"], 180)
        self.assertEqual(preview["shortfall"]["required_minutes"], 180)
        self.assertIn("至少还差 180 分钟", preview["explanation"]["headline"])
        self.assertIn("至少还差 180 分钟", preview["explanation"]["reason"])
        self.assertEqual(self.store.get_task(prep_id)["plan"], {})

        # Availability before the exam is still usable: 09:00-12:00 fits.
        good, _ = self.preview(
            context, availability=[["2026-12-27", "09:00", "15:00"]],
            request_id="prep-before-exam",
        )
        self.assertEqual(good["status"], "feasible")
        blocks = good["proposal"]["blocks"]
        self.assertEqual([(b["task_id"], b["start"], b["end"]) for b in blocks],
                         [(prep_id, "2026-12-27T09:00:00+08:00", "2026-12-27T12:00:00+08:00")])

    def test_manual_plan_requires_event_start_bound_and_reports_missing_minutes(self):
        prep_id = self.prepare_exam()
        url = f"/api/tasks/{prep_id}/plan"
        # After the exam starts -> refused (previously allowed).
        code, res = self.request("POST", url, {
            "at": "2026-12-27T19:00:00+08:00", "minutes": 180, "expected_limit": None,
        })
        self.assertEqual(code, 400, res)
        self.assertIn("原日程开始", res["error"])
        # Crossing the 15:00 start by 120 minutes -> says exactly how many are missing.
        code, res = self.request("POST", url, {
            "at": "2026-12-27T14:00:00+08:00", "minutes": 180, "expected_limit": None,
        })
        self.assertEqual(code, 400, res)
        self.assertIn("还差 120 分钟", res["error"])
        self.assertEqual(self.store.get_task(prep_id)["plan"], {})
        # A plan inside the bound is accepted and exposes the internal bound only.
        code, saved = self.request("POST", url, {
            "at": "2026-12-27T09:00:00+08:00", "minutes": 180,
            "expected_limit": "2026-12-27T15:00:00+08:00",
        })
        self.assertEqual(code, 200, saved)
        task = saved["task"]
        self.assertIsNone(task["deadline"])
        self.assertEqual(task["plan_info"]["limit"], "2026-12-27T15:00:00+08:00")
        self.assertFalse(task["plan_info"]["conflict"])
        self.assertEqual(task["plan"]["at"], "2026-12-27T09:00:00+08:00")
        # Expected-limit is checked (a stale bound is rejected).
        code, res = self.request("POST", url, {
            "at": "2026-12-27T09:00:00+08:00", "minutes": 180,
            "expected_limit": "2026-12-27T14:00:00+08:00",
        })
        self.assertEqual(code, 400, res)
        self.assertIn("正式时间已变动", res["error"])
        # The old null expected_limit for a deadline-free prep still works.
        code, cleared = self.request("POST", url, {"clear": True, "expected_limit": None})
        self.assertEqual(code, 200, cleared)
        code, saved = self.request("POST", url, {
            "at": "2026-12-27T09:00:00+08:00", "minutes": 180, "expected_limit": None,
        })
        self.assertEqual(code, 200, saved)

    def test_adoption_and_reschedule_revalidate_against_event_start(self):
        prep_id = self.prepare_exam()
        context = self.context()
        preview, payload = self.preview(
            context,
            availability=[["2026-12-26", "19:00", "22:30"], ["2026-12-27", "09:00", "14:00"]],
            request_id="prep-adopt-before-exam",
        )
        self.assertEqual(preview["status"], "feasible")
        choices = preview["adoption"]["choices"]
        self.assertTrue(choices, preview["adoption"])
        limit = datetime.fromisoformat("2026-12-27T15:00:00+08:00")
        for choice in choices:
            for entry in choice["entries"]:
                for part in entry["parts"]:
                    start = datetime.fromisoformat(part["at"])
                    self.assertLess(start, limit)
                    self.assertLessEqual(start + timedelta(minutes=part["minutes"]), limit)
        body = {"preview": payload, "fingerprint": choices[0]["fingerprint"],
                "action_id": "prep-bound-adopt-01", "confirm": True}
        code, applied = self.request("POST", "/api/planner/apply", body)
        self.assertEqual(code, 200, applied)
        plan = self.store.get_task(prep_id)["plan"]
        self.assertTrue(plan["segments"])
        # original_limit stays the official limit (None for deadline-free prep)
        self.assertIsNone(plan.get("original_limit"))

        code, state = self.request("GET", "/api/state?light=1")
        serial = next(t for t in state["tasks"] if t["id"] == prep_id)
        self.assertEqual(serial["plan_info"]["limit"], "2026-12-27T15:00:00+08:00")
        self.assertFalse(serial["plan_info"]["conflict"])
        self.assertIsNone(serial["deadline"])

        # Move the exam to 10:00: the adopted 09:00-12:00 segment is now invalid.
        self.reschedule_exam("2026-12-27T10:00:00+08:00")
        context2 = self.context()
        self.assertIn("prep_exam",
                      [m["task_id"] for m in context2["coverage"]["missing"]
                       if m["reason"] == "adoption_conflict"])
        again, _ = self.preview(context2, availability=[["2026-12-27", "09:00", "14:00"]])
        self.assertNotEqual(again["status"], "feasible")
        self.assertEqual(again["adoption"]["choices"], [])

        code, state = self.request("GET", "/api/state?light=1")
        serial = next(t for t in state["tasks"] if t["id"] == prep_id)
        self.assertEqual(serial["plan_info"]["limit"], "2026-12-27T10:00:00+08:00")
        self.assertTrue(serial["plan_info"]["conflict"])
        self.assertEqual(self.store.get_task("exam")["event_start"]["at"],
                         "2026-12-27T10:00:00+08:00")

    def test_prep_replan_after_reschedule_respects_new_event_start(self):
        prep_id = self.prepare_exam()
        context = self.context()
        preview, payload = self.preview(
            context,
            availability=[["2026-12-26", "19:00", "22:30"], ["2026-12-27", "09:00", "14:00"]],
            request_id="prep-replan-origin",
        )
        choices = preview["adoption"]["choices"]
        self.assertTrue(choices, preview["adoption"])
        code, applied = self.request("POST", "/api/planner/apply", {
            "preview": payload, "fingerprint": choices[0]["fingerprint"],
            "action_id": "prep-replan-adopt", "confirm": True,
        })
        self.assertEqual(code, 200, applied)
        old_plan = self.store.get_task(prep_id)["plan"]
        self.assertEqual(old_plan["segments"][0]["at"], "2026-12-27T09:00:00+08:00")

        self.reschedule_exam("2026-12-27T10:00:00+08:00")
        context2 = self.context()
        replan_payload = {
            "mode": "real", "days": 7, "input_revision": context2["input_revision"],
            "availability": [["2026-12-26", "19:00", "20:00"], ["2026-12-27", "06:00", "10:00"]],
            "durations": {"exam": 120}, "compare_candidates": True,
        }
        base = {"task_id": prep_id, "input_revision": context2["input_revision"],
                "operation": "preview", "confirm": True, "preview": replan_payload}
        before = self.snapshot()
        code, draft = self.request("POST", "/api/planner/progress", base)
        self.assertEqual(code, 200, draft)
        self.assertEqual(before, self.snapshot(), "replan preview must be read-only")
        self.assertEqual([(p["at"], p["minutes"]) for p in draft["parts"]],
                         [("2026-12-27T06:00:00+08:00", 180)])
        code, done = self.request("POST", "/api/planner/progress",
                                  dict(base, operation="replan", fingerprint=draft["fingerprint"]))
        self.assertEqual(code, 200, done)
        new_plan = self.store.get_task(prep_id)["plan"]
        self.assertEqual(new_plan["segments"][0]["at"], "2026-12-27T06:00:00+08:00")
        self.assertEqual(new_plan["work"]["limit"], "2026-12-27T10:00:00+08:00")
        self.assertTrue(all(seg["at"] < "2026-12-27T10:00:00+08:00"
                            for seg in new_plan["segments"]))

    def test_date_only_event_start_warns_and_bounds_at_day_start(self):
        prep_id = self.prepare_exam(at="2026-12-29T23:59:59+08:00", precision="date")
        context = self.context()
        included = next(i for i in context["included_tasks"] if i["task_id"] == prep_id)
        self.assertTrue(included["arrange_before_date_only"])
        self.assertEqual(included["arrange_before"], "2026-12-29T00:00:00+08:00")
        self.assertTrue(any("只写了日期" in w and "核对" in w for w in context["warnings"]),
                        context["warnings"])
        preview, _ = self.preview(context)
        self.assertTrue(any("只写了日期" in w for w in preview["explanation"].get("data_warnings", [])),
                        preview["explanation"].get("data_warnings"))
        # A plan on the day itself is refused with the "verify the time" hint.
        url = f"/api/tasks/{prep_id}/plan"
        code, res = self.request("POST", url, {
            "at": "2026-12-29T09:00:00+08:00", "minutes": 60, "expected_limit": None,
        })
        self.assertEqual(code, 400, res)
        self.assertIn("只写了日期", res["error"])
        code, saved = self.request("POST", url, {
            "at": "2026-12-28T09:00:00+08:00", "minutes": 180, "expected_limit": None,
        })
        self.assertEqual(code, 200, saved)
        self.assertFalse(saved["task"]["plan_info"]["conflict"])

    # ── #01: dismissing/cancelling the event asks about preparation ──────
    def test_dismiss_event_asks_how_to_handle_prep_and_keeps_progress(self):
        prep_id = self.prepare_exam()
        code, saved = self.request("POST", f"/api/tasks/{prep_id}/plan", {
            "at": "2026-12-27T09:00:00+08:00", "minutes": 180, "expected_limit": None,
        })
        self.assertEqual(code, 200, saved)

        before = self.snapshot()
        code, res = self.request("POST", "/api/tasks/exam/status", {"status": "dismissed"})
        self.assertEqual(code, 409, res)
        self.assertEqual(res["code"], "prep_disposition_required")
        self.assertEqual(res["prep"]["task_ids"], [prep_id])
        self.assertEqual(res["prep"]["planned_count"], 1)
        self.assertTrue(res["prep"]["has_progress"])
        self.assertEqual([c["value"] for c in res["choices"]], ["keep", "dismiss"])
        self.assertEqual(before, self.snapshot(), "a pending question must not write anything")

        # Keep the preparation task: event dismissed, prep + plan untouched.
        code, res = self.request("POST", "/api/tasks/exam/status",
                                 {"status": "dismissed", "prep_disposition": "keep"})
        self.assertEqual(code, 200, res)
        self.assertEqual(res["prep_disposition"], "keep")
        self.assertEqual(self.store.get_task("exam")["user_status"], "dismissed")
        self.assertEqual(self.store.get_task(prep_id)["user_status"], "open")
        self.assertEqual(self.store.get_task(prep_id)["plan"]["at"], "2026-12-27T09:00:00+08:00")

        self.request("POST", "/api/tasks/exam/status", {"status": "open"})
        code, res = self.request("POST", "/api/tasks/exam/status",
                                 {"status": "dismissed", "prep_disposition": "dismiss"})
        self.assertEqual(code, 200, res)
        self.assertEqual(res["prep_task_ids"], [prep_id])
        self.assertEqual(self.store.get_task("exam")["user_status"], "dismissed")
        self.assertEqual(self.store.get_task(prep_id)["user_status"], "dismissed")
        # Dismissing never clears the saved plan/progress.
        self.assertEqual(self.store.get_task(prep_id)["plan"]["at"], "2026-12-27T09:00:00+08:00")

    def test_bulk_dismiss_and_notice_cancel_ask_the_same_question(self):
        prep_id = self.prepare_exam()
        before = self.snapshot()
        code, res = self.request("POST", "/api/tasks/bulk",
                                 {"ids": ["exam"], "action": "dismissed"})
        self.assertEqual(code, 409, res)
        self.assertEqual(res["code"], "prep_disposition_required")
        self.assertEqual(before, self.snapshot())
        code, res = self.request("POST", "/api/tasks/bulk", {
            "ids": ["exam"], "action": "dismissed", "prep_disposition": "dismiss",
        })
        self.assertEqual(code, 200, res)
        self.assertEqual(res["prep_task_ids"], [prep_id])
        self.assertEqual(self.store.get_task("exam")["user_status"], "dismissed")
        self.assertEqual(self.store.get_task(prep_id)["user_status"], "dismissed")

        # Reopen both and check the notice-correction (cancel) path.
        self.store.set_user_status("exam", "open")
        self.store.set_user_status(prep_id, "open")
        evidence = {
            "message_id": "m_cancel", "platform": "wechat", "conversation_id": "room1",
            "conversation_name": "测试群", "sender_name": "老师",
            "timestamp": "2026-12-26T18:00:00+08:00", "quote": "期末考试取消", "verified": True,
        }
        self.assertTrue(notice_changes.record(
            self.store, self.store.get_task("exam"), evidence, "取消", {}, now_iso()))
        self.store.conn.commit()
        event_id = notice_changes.inbox(self.store)[0]["id"]
        before = self.snapshot()
        code, res = self.request("POST", "/api/notice-changes/resolve",
                                 {"id": event_id, "decision": "apply"})
        self.assertEqual(code, 409, res)
        self.assertEqual(res["code"], "prep_disposition_required")
        self.assertEqual(before, self.snapshot())
        code, res = self.request("POST", "/api/notice-changes/resolve", {
            "id": event_id, "decision": "apply", "prep_disposition": "keep",
        })
        self.assertEqual(code, 200, res)
        self.assertEqual(self.store.get_task("exam")["user_status"], "dismissed")
        self.assertEqual(self.store.get_task(prep_id)["user_status"], "open")

    # ── #04: daily prep owns its anchor date / full demand ───────────────
    def test_daily_prep_owns_anchor_day_and_full_week_shows_1260_minutes(self):
        prep_id, series = self.daily_prep()
        self.assertEqual(len(series), 8)  # today .. today+7 materialised
        context = self.context()
        included = [i for i in context["included_tasks"] if i.get("deadline_ignored")]
        self.assertEqual(len(included), 7)  # today .. today+6 inside the 7-day window
        self.assertEqual(sum(i["estimate_minutes"] for i in included), 1260)
        by_id = {i["task_id"]: i for i in included}
        tomorrow = series[1]
        self.assertEqual(by_id[tomorrow["id"]]["release_at"], "2026-12-27T00:00:00+08:00")
        self.assertEqual(by_id[tomorrow["id"]]["planning_horizon_end"],
                         "2026-12-28T00:00:00+08:00")
        self.assertIsNone(by_id[tomorrow["id"]]["deadline"])
        self.assertTrue(by_id[tomorrow["id"]]["deadline_ignored"])

        before = self.snapshot()
        preview, _ = self.preview(context)
        self.assertEqual(before, self.snapshot(), "preview must not write new occurrences")
        self.assertEqual(preview["status"], "feasible")
        self.assertEqual(sum(t["estimated_minutes"] for t in preview["tasks"]), 1260)
        blocks = preview["proposal"]["blocks"]
        self.assertEqual(len(blocks), 7)
        self.assertEqual(sum(b["real_minutes"] for b in blocks), 1260)
        anchor = {t["id"]: t["recurrence"]["anchor_date"] for t in series}
        for block in blocks:
            # No share is arranged before the day it belongs to.
            self.assertEqual(block["start"][:10], anchor[block["task_id"]])
        self.assertEqual(preview["m2"]["recurrence"]["virtual_created"], 0)

    def test_daily_prep_shortfall_and_no_early_share(self):
        prep_id, series = self.daily_prep()
        context = self.context()
        # Only tonight is free: tomorrow's share must not be pulled into tonight.
        preview, _ = self.preview(
            context, availability=[["2026-12-26", "19:00", "22:30"]],
            request_id="daily-early-share",
        )
        self.assertEqual(preview["status"], "infeasible")
        blocks = preview["proposal"]["blocks"]
        self.assertEqual(blocks, [])
        self.assertEqual(preview["adoption"]["choices"], [])
        self.assertEqual(preview["shortfall_minutes"], 1080)
        self.assertIn("至少还差 1080 分钟", preview["explanation"]["headline"])

        # One hour a day for 7 days = 420 capacity for 1260 demand -> 840 missing.
        availability = [
            [(FIXED_NOW.date() + timedelta(days=i)).isoformat(), "19:00", "20:00"]
            for i in range(7)
        ]
        short, _ = self.preview(context, availability=availability, request_id="daily-short")
        self.assertEqual(short["status"], "infeasible")
        self.assertEqual(short["shortfall_minutes"], 840)
        self.assertEqual(short["shortfall"]["required_minutes"], 1260)
        self.assertEqual(short["shortfall"]["available_minutes"], 420)
        self.assertIn("至少还差 840 分钟", short["explanation"]["headline"])
        self.assertEqual(short["adoption"]["choices"], [])

    def test_dismissed_or_completed_days_are_deducted_without_virtual_instances(self):
        prep_id, series = self.daily_prep()
        total_before = len(self.store.list_tasks())
        # Dismiss the Dec 31 and Jan 1 occurrences.
        self.store.set_user_status(series[-3]["id"], "dismissed")
        self.store.set_user_status(series[-2]["id"], "dismissed")
        context = self.context()
        self.assertEqual(len(self.store.list_tasks()), total_before)
        included = [i for i in context["included_tasks"] if i.get("deadline_ignored")]
        self.assertEqual(len(included), 5)  # Dec 26..30 remain
        self.assertEqual(sum(i["estimate_minutes"] for i in included), 900)
        preview, _ = self.preview(context)
        self.assertEqual(preview["status"], "feasible")
        self.assertEqual(sum(t["estimated_minutes"] for t in preview["tasks"]), 900)
        self.assertEqual(sum(b["real_minutes"] for b in preview["proposal"]["blocks"]), 900)
        self.assertEqual(preview["m2"]["recurrence"]["virtual_created"], 0)
        self.assertFalse(any(t["task_id"].startswith("virtual:")
                             for t in preview["tasks"]))
        self.assertEqual(len(self.store.list_tasks()), total_before)

        # Completing a day is also deducted and never re-materialised by preview.
        self.store.complete_task(series[0]["id"], at="2026-12-26T20:00:00+08:00")
        context2 = self.context()
        included2 = [i for i in context2["included_tasks"] if i.get("deadline_ignored")]
        self.assertEqual(len(included2), 4)
        self.assertEqual(sum(i["estimate_minutes"] for i in included2), 720)
        self.assertEqual(len(self.store.list_tasks()), total_before)

    def test_timed_daily_prep_does_not_virtualise_dismissed_days(self):
        # A timed recurrence used to be virtually expanded again: dismissing
        # Dec 31 + Jan 1 still left 6 x 180 minutes (a ghost Jan 1 copy).
        prep_id, series = self.daily_prep(time="20:00", precision="datetime", raw="每天20:00")
        self.store.set_user_status(series[-3]["id"], "dismissed")
        self.store.set_user_status(series[-2]["id"], "dismissed")
        context = self.context()
        before = self.snapshot()
        preview, _ = self.preview(context)
        self.assertEqual(preview["m2"]["recurrence"]["virtual_created"], 0)
        self.assertEqual(sum(t["estimated_minutes"] for t in preview["tasks"]), 900)
        self.assertFalse(any(t["task_id"].startswith("virtual:") for t in preview["tasks"]))
        self.assertEqual(sum(b["real_minutes"] for b in preview["proposal"]["blocks"]), 900)
        self.assertEqual(before, self.snapshot())

    def test_completing_today_keeps_tomorrow_released(self):
        prep_id, series = self.daily_prep()
        self.store.complete_task(prep_id, at="2026-12-26T20:05:00+08:00")
        before = self.snapshot()
        context = self.context()
        included = [i for i in context["included_tasks"] if i.get("deadline_ignored")]
        self.assertEqual(len(included), 6)
        self.assertEqual(sum(i["estimate_minutes"] for i in included), 1080)
        preview, _ = self.preview(context)
        self.assertEqual(preview["status"], "feasible")
        blocks = preview["proposal"]["blocks"]
        self.assertTrue(all(b["start"] >= "2026-12-27T00:00:00+08:00" for b in blocks))
        self.assertEqual(sum(b["real_minutes"] for b in blocks), 1080)
        self.assertEqual(before, self.snapshot())

    def test_daily_prep_stops_at_event_start(self):
        prep_id, series = self.daily_prep()
        self.reschedule_exam("2026-12-28T10:00:00+08:00")
        context = self.context()
        included = {i["task_id"]: i for i in context["included_tasks"]
                    if i.get("deadline_ignored")}
        self.assertEqual(set(included), {series[0]["id"], series[1]["id"], series[2]["id"]})
        self.assertEqual(included[series[2]["id"]]["planning_horizon_end"],
                         "2026-12-28T10:00:00+08:00")
        self.assertEqual(included[series[1]["id"]]["planning_horizon_end"],
                         "2026-12-28T00:00:00+08:00")
        excluded = {i["task_id"] for i in context["coverage"]["outside_window_items"]}
        for task in series[3:7]:  # Dec 29 .. Jan 1 are after the exam start
            self.assertIn(task["id"], excluded)
        preview, _ = self.preview(context)
        self.assertEqual(preview["status"], "infeasible")
        # Default availability is now the wider 08:00–23:00 (instead of the
        # old 19:00–22:30 evening template), so the same exam-capped series
        # still cannot fit, but only misses 60 minutes instead of 180.
        self.assertEqual(preview["shortfall_minutes"], 60)
        self.assertFalse(any(b["task_id"] == series[2]["id"] and b["start"] >= "2026-12-28T10:00:00+08:00"
                             for b in preview["proposal"]["blocks"]))

    def test_daily_occurrence_cannot_be_arranged_before_its_anchor_day(self):
        prep_id, series = self.daily_prep()
        target = series[3]  # anchor 2026-12-29
        url = f"/api/tasks/{target['id']}/plan"
        # /plan uses the wall clock; Dec 27 is in the future, yet before the
        # occurrence's own day, so it must be refused.
        code, res = self.request("POST", url, {
            "at": "2026-12-27T19:00:00+08:00", "minutes": 180, "expected_limit": None,
        })
        self.assertEqual(code, 400, res)
        self.assertIn("不能提前到当天之前", res["error"])
        self.assertEqual(self.store.get_task(target["id"])["plan"], {})
        code, saved = self.request("POST", url, {
            "at": "2026-12-29T09:00:00+08:00", "minutes": 180, "expected_limit": None,
        })
        self.assertEqual(code, 200, saved)
        self.assertEqual(saved["task"]["plan_info"]["limit"], "2026-12-30T00:00:00+08:00")
        self.assertFalse(saved["task"]["plan_info"]["conflict"])
        # Pushing beyond its own anchor day is refused with the missing minutes.
        code, res = self.request("POST", url, {
            "at": "2026-12-29T22:00:00+08:00", "minutes": 180,
            "expected_limit": "2026-12-30T00:00:00+08:00",
        })
        self.assertEqual(code, 400, res)
        self.assertIn("还差 60 分钟", res["error"])


if __name__ == "__main__":
    unittest.main()
