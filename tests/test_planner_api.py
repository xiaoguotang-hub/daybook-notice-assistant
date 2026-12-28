from __future__ import annotations

import copy
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest import mock

from notice_app.planner.input import ValidationError
from notice_app.planner.service import (
    StaleRevisionError,
    context_for_store,
    preview_for_store,
)
from notice_app.planner.solver import SolveOptions
from notice_app.planner import timeutil as tm
from notice_app.runtime import RuntimeState
from notice_app.server import AppContext, make_server
from notice_app.store import SHANGHAI, Store
from notice_parser.config import Settings

TZ = SHANGHAI
FIXED_NOW = datetime(2026, 12, 26, 18, 45, tzinfo=TZ)


def manual_task(
    task_id: str,
    title: str,
    *,
    status: str = "must_do",
    deadline: dict | None = None,
    event_start: dict | None = None,
    user_status: str = "open",
    review_confirmed: bool = False,
    ai_category: str | None = None,
    evidence: list | None = None,
) -> dict:
    stamp = FIXED_NOW.isoformat(timespec="seconds")
    return {
        "id": task_id,
        "created_at": stamp,
        "updated_at": stamp,
        "last_seen_at": stamp,
        "ai_status": status,
        "ai_category": ai_category or status,
        "title": title,
        "action": title,
        "steps": [],
        "deadline": deadline,
        "event_start": event_start,
        "relevance_reason": "",
        "confidence": 0.98,
        "review_flags": [],
        "uncertainties": [],
        "evidence": evidence or [],
        "recurrence": None,
        "user_status": user_status,
        "review_confirmed": review_confirmed,
    }


def point(text: str, precision: str = "datetime") -> dict:
    return {"at": text, "raw": text, "precision": precision}


class FakeWorker:
    def __init__(self):
        self.triggers = 0
        self.stop_calls = 0

    def trigger(self):
        self.triggers += 1

    def stop_visual(self):
        self.stop_calls += 1


class PlannerServiceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "planner.sqlite3")
        self.worker = FakeWorker()
        self.runtime = RuntimeState(worker_running=True, syncing=False, phase="manual")
        self.ctx = AppContext(
            store=self.store,
            runtime=self.runtime,
            settings=Settings(api_key="test", cache_enabled=False),
            profile_path=None,
            worker=self.worker,
            autostart_info={"installed": True},
            planner_now=FIXED_NOW,
        )
        self.server = make_server(self.ctx, port=0)
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.store.close()
        self._tmp.cleanup()

    def snapshot(self) -> dict:
        return {
            "tasks": copy.deepcopy(self.store.list_tasks()),
            "sources": copy.deepcopy(self.store.list_sources()),
            "events": self.store.conn.execute("SELECT COUNT(*) FROM task_events").fetchone()[0],
            "meta": [tuple(row) for row in self.store.conn.execute("SELECT key,value FROM app_meta ORDER BY key")],
            "changes": self.store.conn.total_changes,
        }

    def request(self, method: str, path: str, body=None, *, headers: dict | None = None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request_headers = {"Content-Type": "application/json"} if data is not None else {}
        request_headers.update(headers or {})
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            method=method,
            headers=request_headers,
        )
        try:
            with self.opener.open(request, timeout=10) as response:
                raw = response.read()
                if response.headers.get("Content-Type", "").startswith("application/json"):
                    return response.status, json.loads(raw.decode("utf-8"))
                return response.status, raw
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            exc.close()
            try:
                return exc.code, json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return exc.code, raw

    def seed(self, tasks: list[dict], plans: dict[str, dict] | None = None):
        self.store.save_manual_tasks(tasks)
        for task in tasks:
            if task.get("user_status", "open") != "open":
                self.store.set_user_status(task["id"], task["user_status"])
        for task_id, plan in (plans or {}).items():
            self.store.save_plan(task_id, plan)

    # ── read-only real mapping ────────────────────────────────────────────

    def test_real_mapping_separates_included_missing_overdue_review_outside(self):
        deadline = point("2026-12-26T22:00:00+08:00")
        tasks = [
            manual_task("t_report", "写报告", deadline=deadline),
            manual_task(
                "t_event",
                "班会",
                status="event",
                deadline=point("2026-12-26T20:00:00+08:00"),
                event_start=point("2026-12-26T20:00:00+08:00"),
            ),
            manual_task("t_date", "只有日期", deadline=point("2026-12-28T23:59:59+08:00", "date")),
            manual_task("t_overdue", "已经过期", deadline=point("2026-12-26T17:00:00+08:00")),
            manual_task("t_outside", "视窗外", deadline=point("2027-01-10T20:00:00+08:00")),
            manual_task(
                "t_review",
                "待核对",
                status="needs_review",
                deadline=point("2026-12-26T21:00:00+08:00"),
            ),
            manual_task(
                "t_done",
                "已完成",
                deadline=deadline,
                user_status="done",
            ),
        ]
        self.seed(tasks)
        before = self.snapshot()
        context = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        after = self.snapshot()
        self.assertEqual(before, after, "context snapshot must be SELECT-only")
        self.assertEqual(context["coverage"]["included"], 0)
        self.assertEqual(context["coverage"]["unknown"], 3)
        self.assertEqual(context["coverage"]["overdue"], 1)
        self.assertEqual(context["coverage"]["pending_review"], 1)
        self.assertEqual(context["coverage"]["outside_window"], 1)
        self.assertEqual(
            {item["task_id"] for item in context["coverage"]["missing"]},
            {"t_report", "t_event", "t_date"},
        )
        self.assertEqual(context["coverage"]["overdue_items"][0]["task_id"], "t_overdue")
        reasons = {item["task_id"]: item["reason"] for item in context["coverage"]["missing"]}
        self.assertEqual(reasons["t_date"], "deadline_date_only")
        self.assertEqual(reasons["t_event"], "event_duration_missing")
        self.assertEqual(reasons["t_report"], "estimate_missing")
        self.assertTrue(context["suggested_available_is_template"])
        self.assertEqual(len(context["suggested_available"]), 7)
        self.assertEqual(context["suggested_available"][0], ["2026-12-26", "08:00", "23:00"])
        self.assertTrue(all(item[1:] == ["08:00", "23:00"] for item in context["suggested_available"]))
        self.assertIn("未确认模板", context["availability_note"])
        self.assertTrue(any("资料不足" in item for item in context["warnings"]))
        self.assertNotIn("t_done", context["coverage"]["excluded"])

    def test_real_preview_uses_overrides_and_editable_availability_without_writes(self):
        self.seed([
            manual_task("t_report", "写报告", deadline=point("2026-12-26T20:00:00+08:00")),
            manual_task(
                "t_event",
                "班会",
                status="event",
                deadline=point("2026-12-26T20:00:00+08:00"),
                event_start=point("2026-12-26T20:00:00+08:00"),
            ),
        ])
        before_context = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        before = self.snapshot()
        payload = {
            "mode": "real",
            "input_revision": before_context["input_revision"],
            "request_id": "svc-1",
            "strategy": "earliest_finish",
            "days": 7,
            "availability": [["2026-12-26", "19:00", "19:30"]],
            "durations": {"t_report": 30, "t_event": 60, "not-in-store": 45},
            "changes": [{"op": "stop_work", "date": "2026-12-26", "at": "19:30"}],
        }
        result = preview_for_store(self.store, payload, now=FIXED_NOW)
        after = self.snapshot()
        self.assertEqual(before, after, "preview must not mutate Store or app_meta")
        self.assertEqual(self.worker.triggers, 0)
        self.assertEqual(self.worker.stop_calls, 0)
        self.assertTrue(result["ok"])
        self.assertTrue(result["read_only"])
        self.assertEqual(result["mode"], "real")
        self.assertEqual(result["request_id"], "svc-1")
        self.assertEqual(result["status"], "feasible")
        self.assertEqual(result["classification"], "feasible")
        self.assertEqual(result["requested"]["at"], "19:30")
        self.assertTrue(result["requested"]["feasible"])
        self.assertEqual(result["requested"]["extend_minutes"], 0)
        self.assertEqual(result["baseline"]["finish_local"], "19:30")
        self.assertEqual(result["proposal"]["blocks"][0]["task_id"], "t_report")
        self.assertEqual(result["proposal"]["blocks"][0]["start"][11:16], "19:00")
        self.assertEqual(result["proposal"]["blocks"][0]["end"][11:16], "19:30")
        self.assertEqual(result["coverage"]["included"], 1)
        self.assertEqual(result["coverage"]["fixed_events"], 1)
        # Event 20:00-21:00 is a fixed busy item; the report ends at 19:30.
        self.assertEqual(result["busy"][0]["id"], "event:t_event")
        self.assertEqual(result["busy"][0]["start"][11:16], "20:00")
        self.assertEqual(result["busy"][0]["end"][11:16], "21:00")
        self.assertFalse(result["is_tight"])
        self.assertEqual(result["tight_items"], [])
        self.assertTrue(any("临时输入" in item for item in result["explanation"]["data_warnings"]))
        self.assertTrue(result["verification"]["ok"])
        # Work can stop at 19:30, but the 20:00 meeting still prevents a fully free evening.
        self.assertFalse(result["requested"]["fully_free"])
        self.assertIn("不能完全自由", result["explanation"]["reason"])

    def test_stop_infeasible_real_derives_extension_and_verified_repair(self):
        self.seed([manual_task("t_report", "写报告", deadline=point("2026-12-26T20:00:00+08:00"))], {"t_report": {"at": "2026-12-26T19:30:00+08:00", "minutes": 30}})
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        self.assertEqual(ctx["coverage"]["included"], 1)
        self.assertEqual(ctx["included_tasks"][0]["mapped_as"], "fixed_personal_plan")
        before = self.snapshot()
        result = preview_for_store(self.store, {
            "mode": "real",
            "input_revision": ctx["input_revision"],
            "stop": "19:00",
        }, now=FIXED_NOW)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(result["status"], "infeasible")
        self.assertEqual(result["classification"], "stop_infeasible")
        self.assertFalse(result["requested"]["feasible"])
        self.assertEqual(result["requested"]["extend_minutes"], 60)
        self.assertEqual(result["baseline"]["finish_local"], "20:00")
        self.assertEqual(result["proposal"]["status"], "infeasible")
        self.assertEqual(result["conflicts"][0]["task_id"], "t_report")
        self.assertEqual(result["conflicts"][0]["kind"], "fixed_work_block")
        self.assertEqual(result["conflicts"][0]["required"], 30)
        stop_repairs = [item for item in result["repairs"] if item["op"] == "stop_work"]
        self.assertEqual(len(stop_repairs), 1)
        self.assertEqual(stop_repairs[0]["at"], "20:00")
        self.assertTrue(stop_repairs[0]["verified"])
        self.assertIn("至少还差 60 分钟", result["explanation"]["headline"])
        self.assertIn("不能移动", result["explanation"]["reason"])
        self.assertEqual(result["tasks"][0]["fixed_start"], "2026-12-26T19:30:00+08:00")
        # The existing plan is echoed and untouched.
        self.assertEqual(self.store.get_task("t_report")["plan"]["minutes"], 30)

    def test_zero_minute_legacy_plan_is_unknown_and_protected_not_zero_work(self):
        self.seed([manual_task("t_plan", "旧计划", deadline=point("2026-12-26T22:00:00+08:00"))], {"t_plan": {"at": "2026-12-26T21:00:00+08:00", "minutes": 0}})
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        self.assertEqual(ctx["coverage"]["included"], 0)
        self.assertEqual(ctx["coverage"]["unknown"], 1)
        self.assertEqual(ctx["coverage"]["missing"][0]["reason"], "estimate_missing")
        self.assertEqual(len(ctx["coverage"]["protected_plans"]), 1)
        result = preview_for_store(self.store, {"mode": "real", "input_revision": ctx["input_revision"], "stop": "20:00"}, now=FIXED_NOW)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["classification"], "missing_data")
        self.assertIsNone(result["requested"]["feasible"])
        self.assertEqual(result["coverage"]["protected_plans"][0]["task_id"], "t_plan")
        self.assertTrue(any(item["kind"] == "protected_plan" for item in result["busy"]))
        self.assertIn("资料不足", result["explanation"]["headline"])
        # Supplying an explicit local estimate includes it as a pinned plan at
        # its existing start and removes the unknown-duration placeholder.
        result2 = preview_for_store(self.store, {"mode": "real", "input_revision": ctx["input_revision"], "durations": {"t_plan": 30}}, now=FIXED_NOW)
        self.assertEqual(result2["status"], "feasible")
        self.assertEqual(result2["classification"], "feasible")
        self.assertTrue(all(item["kind"] != "protected_plan" for item in result2["busy"]))
        self.assertEqual(result2["tasks"][0]["fixed_start"][11:16], "21:00")
        self.assertEqual(self.store.get_task("t_plan")["plan"]["minutes"], 0)

    def test_locked_events_from_real_mapping_are_reported_as_fixed_conflict(self):
        self.seed([
            manual_task("e1", "班会", status="event", deadline=point("2026-12-26T20:00:00+08:00"), event_start=point("2026-12-26T20:00:00+08:00")),
            manual_task("e2", "考试", status="event", deadline=point("2026-12-26T20:30:00+08:00"), event_start=point("2026-12-26T20:30:00+08:00")),
        ])
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        result = preview_for_store(self.store, {
            "mode": "real",
            "input_revision": ctx["input_revision"],
            "durations": {"e1": 60, "e2": 60},
        }, now=FIXED_NOW)
        self.assertEqual(result["status"], "infeasible")
        self.assertEqual(result["classification"], "locked_conflict")
        self.assertEqual(result["proof"], "fixed_conflict")
        self.assertEqual(result["conflicts"][0]["kind"], "locked_overlap")
        self.assertEqual({result["conflicts"][0]["a_id"], result["conflicts"][0]["b_id"]}, {"event:e1", "event:e2"})
        self.assertEqual(result["conflicts"][0]["overlap_minutes"], 30)
        self.assertIn("固定安排相撞", result["explanation"]["headline"])
        self.assertEqual(result["coverage"]["fixed_events"], 2)

    def test_empty_missing_only_overdue_only_and_combined_outcomes(self):
        empty = preview_for_store(self.store, {"mode": "real"}, now=FIXED_NOW)
        self.assertEqual(empty["status"], "feasible")
        self.assertEqual(empty["classification"], "empty")
        self.assertIn("暂没有需要排程", empty["explanation"]["headline"])

        self.seed([manual_task("t_date", "只有日期", deadline=point("2026-12-28T23:59:59+08:00", "date"))])
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        missing = preview_for_store(self.store, {"mode": "real", "input_revision": ctx["input_revision"]}, now=FIXED_NOW)
        self.assertEqual(missing["status"], "unknown")
        self.assertEqual(missing["classification"], "missing_data")
        self.assertIsNone(missing["requested"]["feasible"])
        self.assertIn("资料不足", missing["explanation"]["headline"])
        self.assertNotIn("排不下", missing["explanation"]["headline"])

        self.seed([manual_task("t_late", "逾期", deadline=point("2026-12-26T17:00:00+08:00"))])
        ctx2 = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        overdue = preview_for_store(self.store, {"mode": "real", "input_revision": ctx2["input_revision"]}, now=FIXED_NOW)
        self.assertEqual(overdue["status"], "infeasible")
        self.assertEqual(overdue["classification"], "overdue_and_missing")
        self.assertIn("原截止时间已过", overdue["explanation"]["headline"])
        self.assertEqual(overdue["coverage"]["overdue"], 1)
        self.assertEqual(overdue["coverage"]["unknown"], 1)

    def test_sample_preview_answers_eight_oclock_with_conflict_repairs_and_no_write(self):
        before = self.snapshot()
        result = preview_for_store(self.store, {"mode": "sample", "scenario": "base", "stop": "20:00", "request_id": "ui-17"})
        self.assertEqual(before, self.snapshot())
        self.assertEqual(result["status"], "infeasible")
        self.assertEqual(result["classification"], "stop_infeasible")
        self.assertEqual(result["requested"]["extend_minutes"], 15)
        self.assertEqual(result["requested"]["feasible"], False)
        self.assertEqual(result["baseline"]["finish_local"], "20:15")
        self.assertEqual(result["explanation"]["headline"], "至少还差 15 分钟")
        conflict = result["conflicts"][0]
        self.assertEqual(conflict["task_id"], "B")
        self.assertEqual(conflict["required"], 60)
        self.assertEqual(conflict["best_free"], 45)
        self.assertEqual(conflict["blocking_task_ids"], ["A", "C"])
        self.assertTrue(any(item["op"] == "stop_work" and item["at"] == "20:15" and item["verified"] for item in result["repairs"]))
        self.assertTrue(any(item["op"] == "scenario" and item["scenario_id"] == "extra" and item["at"] == "19:15" for item in result["repairs"]))
        self.assertEqual(result["mode"], "sample")
        self.assertEqual(result["input_revision"], "sample-v1")
        self.assertEqual(result["request_id"], "ui-17")
        self.assertTrue(result["verification"]["ok"])
        self.assertFalse(result["limits"]["write_enabled"])
        self.assertFalse(result["limits"]["apply_enabled"])
        self.assertTrue(result["scenario"]["is_sample"])

        for scenario, stop, expected_status, expected_headline in [
            ("base", "20:15", "feasible", "排得下"),
            ("earlier", "20:15", "infeasible", "至少还差 60 分钟"),
            ("earlier", "21:15", "feasible", "排得下"),
            ("extra", "19:00", "infeasible", "至少还差 15 分钟"),
            ("extra", "19:15", "feasible", "排得下"),
        ]:
            with self.subTest(scenario=scenario, stop=stop):
                item = preview_for_store(self.store, {"mode": "sample", "scenario": scenario, "stop": stop})
                self.assertEqual(item["status"], expected_status)
                self.assertIn(expected_headline, item["explanation"]["headline"])
                self.assertTrue(item["verification"]["ok"])

    def test_sample_tight_and_unproved_and_timeout_classifications(self):
        tight = preview_for_store(self.store, {"mode": "sample", "scenario": "base", "stop": "20:15"})
        self.assertEqual(tight["status"], "feasible")
        self.assertEqual(tight["classification"], "feasible_tight")
        self.assertTrue(tight["is_tight"])
        self.assertIn("tight", tight["flags"])
        self.assertEqual([item["task_id"] for item in tight["tight_items"]], ["B"])
        self.assertIn("没有提交余量", tight["explanation"]["reason"])

        with mock.patch("notice_app.planner.service.PREVIEW_OPTIONS", SolveOptions(max_nodes=0, time_limit_s=5)):
            timeout = preview_for_store(self.store, {"mode": "sample", "scenario": "base", "stop": "20:00"})
        self.assertEqual(timeout["status"], "unknown")
        self.assertEqual(timeout["classification"], "timeout")
        self.assertEqual(timeout["proof"], "timeout")
        self.assertIsNone(timeout["requested"]["feasible"])
        self.assertIn("计算未完成", timeout["explanation"]["headline"])
        self.assertNotIn("排不下", timeout["explanation"]["headline"])
        self.assertNotIn("资料不足", timeout["explanation"]["headline"])

        with mock.patch("notice_app.planner.service.PREVIEW_OPTIONS", SolveOptions(max_nodes=5, time_limit_s=5)):
            unproved = preview_for_store(self.store, {"mode": "sample", "scenario": "base"})
        self.assertEqual(unproved["status"], "feasible")
        self.assertEqual(unproved["classification"], "feasible_unproved")
        self.assertFalse(unproved["optimal"])
        self.assertEqual(unproved["proposal"]["finish_local"], "20:15")
        self.assertIn("可能还能更早", unproved["explanation"]["headline"])
        self.assertTrue(unproved["verification"]["ok"])

    def test_stale_revision_and_invalid_requests_are_rejected_without_writes(self):
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        before = self.snapshot()
        with self.assertRaises(StaleRevisionError):
            preview_for_store(self.store, {"mode": "real", "input_revision": "not-current"}, now=FIXED_NOW)
        bad_payloads = [
            {"mode": "real", "strategy": "fastest"},
            {"mode": "real", "days": 8},
            {"mode": "sample", "scenario": "missing"},
            {"mode": "sample", "changes": [{"op": "delete_everything"}]},
            {"mode": "real", "durations": {"x": -1}},
            {"mode": "real", "availability": [["2026-12-26", "20:00", "20:00"]]},
            {"mode": "real", "stop": "25:99"},
            {"mode": "real", "changes": [{"op": "stop_work", "date": "2026-12-27", "at": "20:00"}]},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(ValidationError) as caught:
                    preview_for_store(self.store, payload, now=FIXED_NOW)
                self.assertTrue(caught.exception.errors)
        self.assertEqual(before, self.snapshot())

    # ── HTTP integration (isolated temp SQLite, ephemeral port) ────────────

    def test_http_context_preview_static_and_readonly_boundary(self):
        day = "2026-12-26"
        self.seed(
            [manual_task(
                "t_http",
                "明天的报告",
                deadline=point(f"{day}T20:00:00+08:00"),
                evidence=[{
                    "message_id": "m_http",
                    "quote": "明天八点前交报告",
                    "verified": True,
                    "platform": "wechat",
                    "conversation_name": "测试群",
                    "sender_name": "老师",
                    "timestamp": "2026-12-26T12:00:00+08:00",
                }],
            )],
            {"t_http": {"at": f"{day}T19:00:00+08:00", "minutes": 30}},
        )
        before = self.snapshot()
        runtime_before = self.runtime.snapshot()
        status, context = self.request("GET", "/api/planner/context?days=7")
        self.assertEqual(status, 200)
        self.assertTrue(context["ok"])
        self.assertEqual(context["coverage"]["included"], 1)
        self.assertEqual(context["coverage"]["unknown"], 0)
        self.assertEqual(len(context["included_tasks"]), 1)
        self.assertTrue(context["input_revision"])

        status, payload = self.request("POST", "/api/planner/preview", {
            "mode": "real",
            "input_revision": context["input_revision"],
            "request_id": "http-1",
            "changes": [{"op": "stop_work", "date": day, "at": "19:00"}],
        })
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"], "infeasible")
        self.assertEqual(payload["requested"]["extend_minutes"], 30)
        self.assertEqual(payload["conflicts"][0]["task_id"], "t_http")
        self.assertEqual(payload["explanation"]["headline"], "至少还差 30 分钟")

        status, ok_payload = self.request("POST", "/api/planner/preview", {
            "mode": "real",
            "input_revision": context["input_revision"],
            "stop": {"date": day, "at": "19:30"},
        })
        self.assertEqual(status, 200)
        self.assertEqual(ok_payload["status"], "feasible")
        self.assertTrue(ok_payload["verification"]["ok"])

        self.assertEqual(before, self.snapshot(), "HTTP preview/context must not touch formal tables")
        self.assertEqual(runtime_before, self.runtime.snapshot())
        self.assertEqual(self.worker.triggers, 0)
        self.assertEqual(self.worker.stop_calls, 0)

        for path, snippet in [("/", b"planner-entry"), ("/assets/planner.js", b"planner-dialog"), ("/assets/planner.css", b".planner-dialog")]:
            status, body = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertIn(snippet, body)

    def test_http_errors_are_structured_and_side_effect_free(self):
        status, payload = self.request("GET", "/api/planner/context?days=0")
        self.assertEqual(status, 400)
        self.assertEqual(payload["status"], "invalid_input")
        self.assertEqual(payload["errors"][0]["field"], "days")
        before = self.snapshot()
        status, payload = self.request("POST", "/api/planner/preview", {
            "mode": "real", "input_revision": "stale"
        })
        self.assertEqual(status, 409)
        self.assertEqual(payload["status"], "stale_context")
        self.assertIn("current_revision", payload)
        status, payload = self.request("POST", "/api/planner/preview", {
            "mode": "real", "changes": [{"op": "delete_everything"}]
        })
        self.assertEqual(status, 400)
        self.assertEqual(payload["status"], "invalid_input")
        self.assertEqual(payload["errors"][0]["field"], "changes[0].op")
        status, payload = self.request("POST", "/api/planner/preview", {"mode": "sample", "scenario": "base", "stop": "20:00"}, headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        status, payload = self.request("POST", "/api/planner/preview", {"mode": "sample", "scenario": "base", "stop": "20:00"}, headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        status, payload = self.request("POST", "/api/planner/preview", {"mode": "sample", "scenario": "base", "stop": "20:00"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "infeasible")
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
