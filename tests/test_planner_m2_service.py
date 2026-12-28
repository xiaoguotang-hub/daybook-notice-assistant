from __future__ import annotations

import copy
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path

from notice_app.planner.service import context_for_store, preview_for_store
from notice_app.planner import timeutil as tm
from notice_app.runtime import RuntimeState
from notice_app.server import AppContext, make_server
from notice_app.store import SHANGHAI, Store
from notice_parser.config import Settings
from tests.test_planner_api import FIXED_NOW, FakeWorker, manual_task, point


class M2ServiceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "m2.sqlite3")
        self.worker = FakeWorker()
        self.runtime = RuntimeState(worker_running=True, syncing=False, phase="manual")
        self.ctx = AppContext(
            store=self.store,
            runtime=self.runtime,
            settings=Settings(api_key="test", cache_enabled=False),
            worker=self.worker,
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

    def seed(self, tasks: list[dict], plans: dict[str, dict] | None = None):
        self.store.save_manual_tasks(tasks)
        for task in tasks:
            if task.get("user_status", "open") != "open":
                self.store.set_user_status(task["id"], task["user_status"])
        for task_id, plan in (plans or {}).items():
            self.store.save_plan(task_id, plan)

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
            with self.opener.open(request, timeout=20) as response:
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

    # ── real M2 assumptions through existing read-only preview ─────────────

    def test_real_m2_timetable_resource_travel_split_dependency_candidates(self):
        self.seed(
            [
                manual_task("A", "报告", deadline=point("2026-12-26T22:00:00+08:00")),
                manual_task("B", "展示", deadline=point("2026-12-26T22:30:00+08:00")),
            ],
            {"A": {"minutes": 60}, "B": {"minutes": 30}},
        )
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        before = self.snapshot()
        payload = {
            "mode": "real",
            "input_revision": ctx["input_revision"],
            "request_id": "m2-real-1",
            "availability": [["2026-12-26", "19:00", "22:00"]],
            "task_rules": {
                "A": {"estimated_minutes": 60, "min_chunk_minutes": 30, "max_chunk_minutes": 60, "max_chunks": 3, "splittable": True, "location": "宿舍"},
                "B": {"estimated_minutes": 30, "min_chunk_minutes": 15, "max_chunk_minutes": 30, "max_chunks": 2, "splittable": False, "depends_on": ["A"], "location": "教室", "resources": ["room"]},
            },
            "resources": [{"id": "room", "name": "研讨室", "kind": "place"}],
            "resource_windows": [{"resource_id": "room", "date": "2026-12-26", "start": "19:00", "end": "22:00"}],
            "travel_times": [
                {"from": "宿舍", "to": "教室", "minutes": 15},
                {"from": "教室", "to": "宿舍", "minutes": 15},
            ],
            "weekly_classes": [
                {"id": "sat-class", "title": "周六晚课", "weekday": 6, "start": "19:00", "end": "19:30", "weeks": "all", "location": "教学楼"}
            ],
            "stress": True,
            "compare_candidates": True,
        }
        # Class is at a third location; travel to/from both work locations is
        # explicitly provided so no teleport is assumed.
        payload["travel_times"] += [
            {"from": "宿舍", "to": "教学楼", "minutes": 15},
            {"from": "教学楼", "to": "宿舍", "minutes": 15},
            {"from": "教室", "to": "教学楼", "minutes": 15},
            {"from": "教学楼", "to": "教室", "minutes": 15},
        ]
        result = preview_for_store(self.store, payload, now=FIXED_NOW)
        self.assertEqual(before, self.snapshot(), "M2 preview must stay read-only")
        self.assertEqual(self.worker.triggers, 0)
        self.assertEqual(result["planner_version"], "m2")
        self.assertEqual(result["status"], "feasible")
        self.assertTrue(result["verification"]["ok"])
        self.assertEqual(result["tasks"][0]["chunk_options"], [[30, 30], [60]])
        self.assertEqual(result["tasks"][1]["depends_on"], ["A"])
        self.assertEqual(result["tasks"][1]["resources"], ["room"])
        self.assertEqual(result["busy"][0]["kind"], "course")
        self.assertEqual(result["busy"][0]["location"], "教学楼")
        self.assertTrue(result["m2"]["travel_enabled"])
        self.assertEqual({item["id"] for item in result["m2"]["resources"]}, {"room"})
        # Candidate comparison and stress are both present in M2-primary mode.
        self.assertEqual([item["id"] for item in result["candidates"]], ["earliest_finish", "deadline_buffer"])
        self.assertTrue(all(item["verification"]["ok"] for item in result["candidates"]))
        self.assertIn("summary", result["candidate_comparison"])
        self.assertEqual(result["stress"]["total"], 3)
        # Dependency: B starts after every A block ends; B has travel after A.
        a_end = max(block["end_minute"] for block in result["proposal"]["blocks"] if block["task_id"] == "A")
        b_start = min(block["start_minute"] for block in result["proposal"]["blocks"] if block["task_id"] == "B")
        self.assertGreaterEqual(b_start, a_end + 15)
        self.assertTrue(all(block["location"] == "宿舍" for block in result["proposal"]["blocks"] if block["task_id"] == "A"))
        self.assertTrue(all(block["location"] == "教室" for block in result["proposal"]["blocks"] if block["task_id"] == "B"))

    def test_real_stop_limit_with_m2_uses_extend_repair_not_false_travel_reason(self):
        self.seed(
            [manual_task("A", "报告", deadline=point("2026-12-26T22:00:00+08:00"))],
            {"A": {"minutes": 60}},
        )
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        payload = {
            "mode": "real",
            "input_revision": ctx["input_revision"],
            "availability": [["2026-12-26", "19:00", "22:00"]],
            "stop": "20:00",
            "task_rules": {
                "A": {"estimated_minutes": 60, "min_chunk_minutes": 30, "max_chunk_minutes": 60, "max_chunks": 2, "splittable": True, "location": "宿舍"}
            },
            "weekly_classes": [
                {"id": "c", "title": "晚课", "weekday": 6, "start": "19:00", "end": "19:30", "weeks": "all", "location": "教学楼"}
            ],
            "travel_times": [
                {"from": "教学楼", "to": "宿舍", "minutes": 15},
                {"from": "宿舍", "to": "教学楼", "minutes": 15},
            ],
        }
        result = preview_for_store(self.store, payload, now=FIXED_NOW)
        self.assertEqual(result["status"], "infeasible")
        self.assertEqual(result["classification"], "stop_infeasible")
        self.assertEqual(result["baseline"]["finish_local"], "20:45")  # 19:45-20:15,20:15-20:45
        self.assertEqual(result["requested"]["extend_minutes"], 45)
        self.assertIn("至少还差 45 分钟", result["explanation"]["headline"])
        # The stop limit, not travel, is the reason for failure.
        self.assertNotIn("没有假设可以瞬移", result["explanation"]["reason"])
        self.assertTrue(any(item["op"] == "stop_work" and item["at"] == "20:45" and item["verified"] for item in result["repairs"]))

    def test_real_ics_preview_only_then_include_and_weekly_class(self):
        self.seed(
            [manual_task("A", "作业", deadline=point("2026-12-26T21:00:00+08:00"))],
            {"A": {"minutes": 30}},
        )
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        ics = "\n".join(
            [
                "BEGIN:VCALENDAR",
                "BEGIN:VEVENT",
                "UID:m2-ics-1",
                "SUMMARY:线上讲座",
                "DTSTART:20261226T120000Z",  # 20:00 +08
                "DTEND:20261226T123000Z",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:bad-monthly",
                "SUMMARY:月度日程不支持",
                "DTSTART:20261226T130000Z",
                "DTEND:20261226T140000Z",
                "RRULE:FREQ=MONTHLY;BYMONTHDAY=26",
                "END:VEVENT",
                "END:VCALENDAR",
            ]
        )
        base_payload = {
            "mode": "real",
            "input_revision": ctx["input_revision"],
            "availability": [["2026-12-26", "19:00", "22:00"]],
            "weekly_classes": [
                {"id": "c", "title": "每周课", "weekday": 6, "start": "19:00", "end": "20:00", "weeks": "all"}
            ],
            "ics_text": ics,
        }
        before = self.snapshot()
        preview_only = preview_for_store(self.store, {**base_payload, "ics_include": False}, now=FIXED_NOW)
        self.assertEqual(preview_only["status"], "feasible")
        self.assertEqual(preview_only["baseline"]["finish_local"], "20:30")
        self.assertFalse(preview_only["m2"]["ics_included"])
        self.assertEqual(preview_only["m2"]["ics"]["counts"]["occurrences_in_window"], 1)
        self.assertEqual(preview_only["m2"]["ics"]["unsupported"][0]["reason"], "unsupported_rrule")
        self.assertEqual(preview_only["coverage"]["ics_events"], 0)
        self.assertTrue(all(item["kind"] != "ics" for item in preview_only["busy"]))
        included = preview_for_store(self.store, {**base_payload, "ics_include": True}, now=FIXED_NOW)
        self.assertTrue(included["m2"]["ics_included"])
        self.assertEqual(included["coverage"]["ics_events"], 1)
        self.assertEqual(included["baseline"]["finish_local"], "21:00")
        self.assertEqual(included["status"], "feasible")
        self.assertTrue(included["is_tight"])
        self.assertEqual(included["classification"], "feasible_tight")
        self.assertEqual(before, self.snapshot(), "ICS preview/include never writes meta/task rows")

    def test_recurring_virtual_expansion_on_real_store_dedupes_closed_next_instance(self):
        recurring_rule = {"freq": "daily", "time": "20:00", "precision": "datetime", "raw": "每天20:00", "series_id": "daily-series"}
        current = manual_task("R", "每日任务", deadline=point("2026-12-26T20:00:00+08:00"))
        current["recurrence"] = recurring_rule
        closed_next = manual_task("R-closed-next", "每日任务", deadline=point("2026-12-27T20:00:00+08:00"), user_status="dismissed")
        closed_next["recurrence"] = recurring_rule
        self.seed([current, closed_next], {"R": {"minutes": 30}})
        before = self.snapshot()
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        self.assertEqual(ctx["recurrence_report"]["deduped"], 1)
        self.assertGreater(ctx["recurrence_report"]["virtual_created"], 0)
        virtual = [task for task in ctx["included_tasks"] if task.get("virtual")]
        self.assertTrue(virtual)
        self.assertNotIn("2026-12-27T20:00:00+08:00", [task["deadline"] for task in virtual])
        self.assertIn("2026-12-28T20:00:00+08:00", [task["deadline"] for task in virtual])
        # The closed formal next instance is not resurrected/opened in the draft.
        result = preview_for_store(self.store, {"mode": "real", "compare_candidates": True}, now=FIXED_NOW)
        self.assertEqual(before, self.snapshot())
        ids = [task["task_id"] for task in result["tasks"]]
        self.assertIn("R", ids)
        self.assertNotIn("R-closed-next", ids)
        self.assertTrue(any(task_id.startswith("virtual:daily-series:") for task_id in ids))
        self.assertEqual(len([task["deadline"] for task in result["tasks"]]), len({task["deadline"] for task in result["tasks"]}))
        self.assertTrue(result["verification"]["ok"])
        self.assertEqual(result["coverage"]["virtual_instances"], len(virtual))

    def test_task_rule_can_backfill_missing_estimate_and_zero_stays_unknown(self):
        self.seed([manual_task("t_missing", "待补估时", deadline=point("2026-12-26T22:00:00+08:00"))])
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        self.assertEqual(ctx["coverage"]["unknown"], 1)
        before = self.snapshot()
        filled = preview_for_store(self.store, {
            "mode": "real",
            "input_revision": ctx["input_revision"],
            "availability": [["2026-12-26", "19:00", "22:00"]],
            "task_rules": {"t_missing": {"estimated_minutes": 30, "splittable": False}},
        }, now=FIXED_NOW)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(filled["status"], "feasible")
        self.assertEqual(filled["coverage"]["unknown"], 0)
        self.assertEqual(filled["coverage"]["included"], 1)
        self.assertEqual(filled["tasks"][0]["estimated_minutes"], 30)
        self.assertIsNone(self.store.get_task("t_missing")["plan"].get("minutes"))

        self.seed([manual_task("t_known", "已有估时", deadline=point("2026-12-26T22:00:00+08:00"))], {"t_known": {"minutes": 30}})
        ctx2 = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        zeroed = preview_for_store(self.store, {
            "mode": "real",
            "input_revision": ctx2["input_revision"],
            "task_rules": {"t_known": {"estimated_minutes": 0}},
        }, now=FIXED_NOW)
        self.assertEqual(zeroed["status"], "unknown")
        self.assertEqual(zeroed["classification"], "missing_data")
        self.assertEqual(zeroed["coverage"]["included"], 0)
        self.assertGreaterEqual(zeroed["coverage"]["unknown"], 1)
        self.assertIn("资料不足", zeroed["explanation"]["headline"])
        self.assertEqual(self.store.get_task("t_known")["plan"]["minutes"], 30)

    def test_model_truncated_is_reported_as_unproved_not_claimed_earliest(self):
        self.seed(
            [manual_task("S", "可拆截断", deadline=point("2026-12-26T22:00:00+08:00"))],
            {"S": {"minutes": 90}},
        )
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        result = preview_for_store(self.store, {
            "mode": "real",
            "input_revision": ctx["input_revision"],
            "availability": [["2026-12-26", "19:00", "22:00"]],
            "task_rules": {
                "S": {"estimated_minutes": 90, "min_chunk_minutes": 15, "max_chunk_minutes": 90, "max_chunks": 4, "splittable": True}
            },
        }, now=FIXED_NOW)
        self.assertEqual(result["planner_version"], "m2")
        self.assertEqual(result["status"], "feasible")
        self.assertEqual(result["classification"], "feasible_unproved")
        self.assertEqual(result["proof"], "model_truncated")
        self.assertFalse(result["optimal"])
        self.assertTrue(result["feasible"])
        self.assertIn("unproved_optimal", result["flags"])
        self.assertTrue(result["verification"]["ok"])
        self.assertIn("split_options_truncated:S", result["m2"]["incomplete_reasons"])
        self.assertIn("可能还能更早", result["explanation"]["headline"])
        self.assertNotIn("最早 20:30 可以收工", result["explanation"]["headline"])
        self.assertIn("尚未证明最早", result["explanation"]["reason"])
        self.assertIn("截断", result["explanation"]["reason"])

    def test_home_location_reaches_tutor_and_protected_work(self):
        home = "西山一号学生宿舍"
        room = "综合教学1号楼 机房410-412"
        self.seed([
            manual_task("T", "给学生上物理家教", status="event",
                        event_start=point("2026-12-26T20:15:00+08:00")),
            manual_task("A", "工程图学课程设计 03", deadline=point("2026-12-26T22:00:00+08:00")),
        ], {"A": {"at": "2026-12-26T19:00:00+08:00", "minutes": 60,
                  "segments": [{"at":"2026-12-26T19:00:00+08:00", "minutes":60, "location":"旧地点"}]}})
        before = self.snapshot()
        payload = {"mode":"real","days":7,"durations":{"T":60},
                   "availability":[["2026-12-26","19:00","22:30"]],
                   "task_rules":{"T":{"location":home},"A":{"location":room}},
                   "travel_times":[{"from":room,"to":home,"minutes":12}]}
        result = preview_for_store(self.store, payload, now=FIXED_NOW)
        self.assertEqual({b["location"] for b in result["busy"]}, {home, room})
        self.assertTrue(result["verification"]["ok"])
        self.assertEqual(result["status"], "feasible")
        payload["travel_times"][0]["minutes"] = 25
        late = preview_for_store(self.store, payload, now=FIXED_NOW)
        self.assertNotEqual(late["status"], "feasible")
        self.assertEqual(before, self.snapshot())

    def test_task_rule_location_reaches_fixed_event_for_travel(self):
        self.seed(
            [
                manual_task("E", "学院学代会参会", status="event", event_start=point("2026-12-26T20:00:00+08:00")),
                manual_task("A", "报告", deadline=point("2026-12-26T22:30:00+08:00")),
            ],
            {"A": {"minutes": 60}},
        )
        ctx = context_for_store(self.store, now=int(FIXED_NOW.timestamp() // 60))
        payload = {
            "mode": "real",
            "input_revision": ctx["input_revision"],
            "availability": [["2026-12-26", "19:00", "22:30"]],
            "durations": {"E": 60},
            "task_rules": {
                "E": {"location": "学生文化中心"},
                "A": {"estimated_minutes": 60, "location": "综合一号教学楼"},
            },
            "travel_times": [
                {"from": "学生文化中心", "to": "综合一号教学楼", "minutes": 9},
                {"from": "综合一号教学楼", "to": "学生文化中心", "minutes": 9},
            ],
        }
        result = preview_for_store(self.store, payload, now=FIXED_NOW)
        event = next(item for item in result["busy"] if item.get("title") == "学院学代会参会")
        self.assertEqual(event.get("location"), "学生文化中心")
        self.assertEqual(result["status"], "feasible")
        self.assertTrue(result["verification"]["ok"])
        blocks = result["proposal"]["blocks"]
        self.assertTrue(all(block.get("location") in {"学生文化中心", "综合一号教学楼"} for block in blocks))

    # ── HTTP route regression with existing read-only endpoint ─────────────

    def test_http_sample_candidates_and_m2_real_preview_validation(self):
        before = self.snapshot()
        status, sample = self.request("POST", "/api/planner/preview", {
            "mode": "sample", "scenario": "base", "stop": "20:00", "compare_candidates": True,
        })
        self.assertEqual(status, 200)
        self.assertEqual(sample["planner_version"], "m1")  # M1 top-level contract preserved
        self.assertEqual([item["id"] for item in sample["candidates"]], ["earliest_finish", "deadline_buffer"])
        self.assertEqual(sample["candidates"][0]["finish_local"], "20:15")
        self.assertEqual(sample["candidates"][1]["finish_local"], "21:15")
        self.assertIn("晚 60 分钟", sample["candidate_comparison"]["summary"])
        self.assertEqual(sample["status"], "infeasible")
        self.assertTrue(sample["verification"]["ok"])

        self.seed(
            [manual_task("H", "HTTP M2", deadline=point("2026-12-26T22:00:00+08:00"))],
            {"H": {"minutes": 40}},
        )
        before = self.snapshot()
        status, ctx = self.request("GET", "/api/planner/context?days=7")
        self.assertEqual(status, 200)
        status, payload = self.request("POST", "/api/planner/preview", {
            "mode": "real",
            "input_revision": ctx["input_revision"],
            "availability": [["2026-12-26", "19:00", "22:00"]],
            "task_rules": {
                "H": {"estimated_minutes": 60, "min_chunk_minutes": 30, "max_chunk_minutes": 60, "max_chunks": 2, "splittable": True}
            },
            "compare_candidates": True,
            "stress": True,
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["planner_version"], "m2")
        self.assertEqual(payload["status"], "feasible")
        self.assertTrue(payload["verification"]["ok"])
        self.assertEqual([item["id"] for item in payload["candidates"]], ["earliest_finish", "deadline_buffer"])
        self.assertEqual(payload["stress"]["total"], 3)
        self.assertEqual(before, self.snapshot(), "HTTP M2 preview remains read-only")
        self.assertEqual(self.worker.triggers, 0)

        status, invalid = self.request("POST", "/api/planner/preview", {
            "mode": "real", "task_rules": {"H": {"bogus": 1}}
        })
        self.assertEqual(status, 400)
        self.assertEqual(invalid["status"], "invalid_input")
        self.assertTrue(invalid["errors"][0]["field"].startswith("task_rules.H"))
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
