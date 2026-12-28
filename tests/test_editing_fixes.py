"""Regression coverage for DEVELOPMENT_LOG #07 (edit/undo) and #08 (visible bulk selection)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from notice_app.runtime import RuntimeState
from notice_app.server import AppContext, make_server
from notice_app.store import SHANGHAI, Store
from notice_parser.config import Settings

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "notice_app" / "web" / "app.js"


def _task(task_id: str, title: str, *, status: str = "must_do", category: str = "must_do",
          action: str = "提交申请表", due: str | None = None) -> dict:
    when = due or (datetime.now(SHANGHAI) + timedelta(days=5)).replace(microsecond=0).isoformat()
    return {
        "id": task_id,
        "status": status,
        "ai_category": category,
        "title": title,
        "action": action,
        "steps": [],
        "deadline": {"raw": "五天后", "at": when, "precision": "datetime"},
        "event_start": None,
        "relevance_reason": "回归测试",
        "confidence": 0.9,
        "review_flags": [],
        "uncertainties": [],
        "evidence": [],
    }


class _ServerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "state.sqlite3")
        self.runtime = RuntimeState(
            worker_running=True, phase="sleeping", syncing=False,
            exporter={"available": True, "mode": "python-source"},
            last_cycle_finished_at=None, last_error=None,
        )
        self.ctx = AppContext(
            store=self.store,
            runtime=self.runtime,
            settings=Settings(api_key="test", cache_enabled=False),
            profile_path=None,
            worker=None,
            autostart_info=None,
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

    def request(self, method: str, path: str, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            exc.close()
            return exc.code, json.loads(raw.decode("utf-8"))

    def edit(self, task_id: str, **payload):
        body = {"steps": [], "time_text": ""}
        body.update(payload)
        return self.request("POST", f"/api/tasks/{task_id}/edit", body)

    def undo(self, task_id: str, edit_id):
        return self.request("POST", f"/api/tasks/{task_id}/undo-edit", {"edit_id": edit_id})

    @staticmethod
    def tab_base(task: dict) -> dict:
        return {key: task[key] for key in
                ("title", "action", "steps", "deadline", "event_start", "recurrence", "user_status")}


class EditUndoRegression(_ServerCase):
    """#07: title edits must not confirm/unsnooze, and undo is record-scoped."""

    def setUp(self):
        super().setUp()
        self.store.save_manual_tasks([
            _task("t_review", "待确认的原标题", status="needs_review", category="maybe",
                  action="核对通知"),
            _task("t_other", "另一项待办"),
        ])
        self.snoozed_until = (datetime.now(SHANGHAI) + timedelta(hours=24)).replace(
            microsecond=0).isoformat()
        self.store.snooze_task("t_review", self.snoozed_until)

    def test_title_only_edit_keeps_review_snooze_and_other_fields(self):
        before = self.store.get_task("t_review")
        self.assertFalse(before["review_confirmed"])
        self.assertIsNone(before["confirmed_at"])
        self.assertEqual(before["snoozed_until"], self.snoozed_until)

        status, payload = self.edit(
            "t_review", title="待确认的改错字标题", action=before["action"], steps=before["steps"],
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["changed"])
        self.assertIsInstance(payload["edit_id"], int)

        task = payload["task"]
        self.assertEqual(task["title"], "待确认的改错字标题")
        self.assertEqual(task["action"], before["action"])
        self.assertEqual(task["steps"], before["steps"])
        self.assertEqual(task["deadline"], before["deadline"])
        self.assertEqual(task["user_status"], "open")
        # The title edit must not turn 待确认 into 已确认/必须处理 or clear 稍后.
        self.assertFalse(task["review_confirmed"])
        self.assertEqual(task["display_status"], "needs_review")
        self.assertEqual(task["snoozed_until"], self.snoozed_until)
        self.assertTrue(task["snooze_active"])

        saved = self.store.get_task("t_review")
        self.assertFalse(saved["review_confirmed"])
        self.assertIsNone(saved["confirmed_at"])
        self.assertEqual(saved["snoozed_until"], self.snoozed_until)
        self.assertEqual(saved["deadline"], before["deadline"])
        history = self.store.task_history("t_review")
        self.assertEqual(history[0]["kind"], "user_edit")
        self.assertEqual(list(history[0]["detail"]["changes"]), ["title"])

    def test_no_change_save_offers_no_undo_and_cannot_revert_older_edit(self):
        status, first = self.edit("t_other", title="B标题")
        self.assertEqual(status, 200, first)
        self.assertTrue(first["changed"])
        first_edit_id = first["edit_id"]
        history_before = [h for h in self.store.task_history("t_other") if h["kind"] == "user_edit"]
        self.assertEqual(len(history_before), 1)

        status, unchanged = self.edit("t_other", title="B标题")
        self.assertEqual(status, 200, unchanged)
        self.assertFalse(unchanged["changed"])
        self.assertIsNone(unchanged["edit_id"])
        self.assertEqual(unchanged["task"]["title"], "B标题")
        history_after = [h for h in self.store.task_history("t_other") if h["kind"] == "user_edit"]
        self.assertEqual(len(history_after), 1)

        for body in ({}, {"edit_id": None}, {"edit_id": "not-a-number"}):
            status, payload = self.request("POST", "/api/tasks/t_other/undo-edit", body)
            self.assertEqual(status, 400, (body, payload))
        # A no-change save is a newer save attempt: the previous edit id is stale.
        status, payload = self.undo("t_other", first_edit_id)
        self.assertEqual(status, 409, payload)
        self.assertEqual(self.store.get_task("t_other")["title"], "B标题")

        status, payload = self.undo("t_other", 999999)
        self.assertEqual(status, 400, payload)
        self.assertEqual(self.store.get_task("t_other")["title"], "B标题")

    def test_other_edit_fields_also_keep_review_and_snooze_state(self):
        before = self.store.get_task("t_review")
        status, payload = self.edit(
            "t_review", title=before["title"], action="换一个核对动作", steps=["第一步"],
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["changed"])
        task = payload["task"]
        self.assertEqual(task["action"], "换一个核对动作")
        self.assertEqual(task["steps"], ["第一步"])
        self.assertFalse(task["review_confirmed"])
        self.assertEqual(task["display_status"], "needs_review")
        self.assertEqual(task["snoozed_until"], self.snoozed_until)
        self.assertTrue(task["snooze_active"])

        # A changed timepoint is still not an explicit confirmation/snooze action.
        moved = {"raw": "再晚一天", "at": (datetime.now(SHANGHAI) + timedelta(days=6)).replace(
            microsecond=0).isoformat(), "precision": "datetime"}
        updated = self.store.edit_task(
            "t_review", title=task["title"], action=task["action"], steps=task["steps"],
            deadline=moved, event_start=None, recurrence=None,
        )
        self.assertEqual(updated["deadline"]["at"], moved["at"])
        self.assertFalse(updated["review_confirmed"])
        self.assertIsNone(updated["confirmed_at"])
        self.assertEqual(updated["snoozed_until"], self.snoozed_until)

    def test_undo_reverts_only_the_named_latest_edit(self):
        original = self.store.get_task("t_other")
        status, first = self.edit("t_other", title="第一次修改")
        self.assertEqual(status, 200, first)
        status, second = self.edit(
            "t_other", title=first["task"]["title"], action="另一处动作",
        )
        self.assertEqual(status, 200, second)
        self.assertTrue(second["changed"])
        self.assertEqual(second["task"]["title"], "第一次修改")

        # The first record is no longer the latest edit, so it cannot be undone.
        status, payload = self.undo("t_other", first["edit_id"])
        self.assertEqual(status, 409, payload)
        self.assertEqual(self.store.get_task("t_other")["title"], "第一次修改")
        self.assertEqual(self.store.get_task("t_other")["action"], "另一处动作")

        # Undoing the second record restores only the action, keeping the first title edit.
        status, payload = self.undo("t_other", second["edit_id"])
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["task"]["title"], "第一次修改")
        self.assertEqual(payload["task"]["action"], original["action"])
        # The same edit record cannot be undone twice.
        status, payload = self.undo("t_other", second["edit_id"])
        self.assertEqual(status, 409, payload)
        self.assertEqual(self.store.get_task("t_other")["action"], original["action"])

        # A conflicting later edit on the same field is rejected; the newer value survives.
        status, third = self.edit("t_other", title="第三次修改")
        status, fourth = self.edit("t_other", title="第四次修改")
        self.assertEqual((status, fourth["changed"]), (200, True))
        status, payload = self.undo("t_other", third["edit_id"])
        self.assertEqual(status, 409, payload)
        self.assertEqual(self.store.get_task("t_other")["title"], "第四次修改")
        status, payload = self.undo("t_other", fourth["edit_id"])
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["task"]["title"], "第三次修改")

        # Edit ids are task-scoped: another task cannot use them.
        status, payload = self.undo("t_review", fourth["edit_id"])
        self.assertEqual(status, 400, payload)
        status, payload = self.undo("t_missing", fourth["edit_id"])
        self.assertEqual(status, 404, payload)

    def test_cross_tab_edits_and_later_state_changes_stay_consistent(self):
        loaded = self.tab_base(self.store.get_task("t_other"))

        # Tab A edits the title. Tab B still has the old base and must not overwrite it.
        status, tab_a = self.edit("t_other", title="B标题", action=loaded["action"],
                                  steps=loaded["steps"], base=loaded)
        self.assertEqual(status, 200, tab_a)
        status, stale = self.edit("t_other", title="C标题", action=loaded["action"],
                                  steps=loaded["steps"], base=loaded)
        self.assertEqual(status, 400, stale)
        self.assertEqual(self.store.get_task("t_other")["title"], "B标题")

        # Tab B refreshes, changes another field. Tab A's older undo is now stale.
        refreshed = self.tab_base(self.store.get_task("t_other"))
        status, tab_b = self.edit("t_other", title=refreshed["title"], action="TabB动作",
                                  steps=refreshed["steps"], base=refreshed)
        self.assertEqual(status, 200, tab_b)
        status, payload = self.undo("t_other", tab_a["edit_id"])
        self.assertEqual(status, 409, payload)
        self.assertEqual(self.store.get_task("t_other")["title"], "B标题")
        self.assertEqual(self.store.get_task("t_other")["action"], "TabB动作")

        status, payload = self.undo("t_other", tab_b["edit_id"])
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["task"]["title"], "B标题")
        self.assertEqual(payload["task"]["action"], loaded["action"])

        # Another tab explicitly confirms and snoozes after this edit. Undo must
        # restore the title but leave those explicit states alone.
        status, latest = self.edit("t_other", title="C标题")
        self.assertEqual(status, 200, latest)
        self.assertEqual(self.request("POST", "/api/tasks/t_other/confirm", {"confirmed": True})[0], 200)
        status, snoozed = self.request("POST", "/api/tasks/t_other/snooze", {"hours": 24})
        self.assertEqual(status, 200, snoozed)
        snooze_until = self.store.get_task("t_other")["snoozed_until"]
        self.assertTrue(snooze_until)
        status, payload = self.undo("t_other", latest["edit_id"])
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["task"]["title"], "B标题")
        self.assertTrue(payload["task"]["review_confirmed"])
        self.assertEqual(payload["task"]["snoozed_until"], snooze_until)


class BulkServerRegression(_ServerCase):
    """The visible-ID set chosen by the UI can be sent for every bulk action."""

    def setUp(self):
        super().setUp()
        self.store.save_manual_tasks([
            _task("t_a", "Alpha 独立事项"),
            _task("t_b", "Beta report 报告"),
            _task("t_c", "Gamma report 报告"),
        ])

    def test_bulk_done_dismissed_snooze_and_undo_only_touch_submitted_ids(self):
        visible = ["t_b", "t_c"]
        for action in ("done", "dismissed", "snooze"):
            status, result = self.request("POST", "/api/tasks/bulk", {"ids": visible, "action": action})
            self.assertEqual(status, 200, (action, result))
            hidden = self.store.get_task("t_a")
            self.assertEqual(hidden["user_status"], "open")
            self.assertIsNone(hidden["snoozed_until"])
            for task_id in visible:
                task = self.store.get_task(task_id)
                if action == "snooze":
                    self.assertEqual(task["user_status"], "open")
                    self.assertTrue(task["snoozed_until"])
                else:
                    self.assertEqual(task["user_status"], action)

            status, undone = self.request("POST", "/api/tasks/bulk", {
                "ids": visible, "action": "undo", "undo": result["undo"],
            })
            self.assertEqual(status, 200, (action, undone))
            for task_id in visible:
                task = self.store.get_task(task_id)
                self.assertEqual(task["user_status"], "open")
                self.assertIsNone(task["snoozed_until"])
            self.assertEqual(self.store.get_task("t_a")["user_status"], "open")


class BulkSelectionLogic(unittest.TestCase):
    """#08: exercise the real JS selection helpers in Node with a DOM-free harness."""

    @classmethod
    def setUpClass(cls):
        cls.app_js = APP_JS.read_text(encoding="utf-8")

    def test_visible_selection_helpers(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node 不在 PATH；仍会做静态接线断言")
        script = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
const start = src.indexOf("// <bulk-selection-logic>");
const end = src.indexOf("// </bulk-selection-logic>");
if (start < 0 || end < 0) throw new Error("missing bulk-selection-logic markers");
const block = src.slice(start, end);
const api = new Function(block + "; return {pruneSelectionToVisible, selectAllVisible, visibleSelectedIds};")();
const out = {};
let selected = new Set(["t_a"]);
api.pruneSelectionToVisible(selected, ["t_b", "t_c"]);
out.afterPrune = [...selected];
api.selectAllVisible(selected, ["t_b", "t_c"]);
out.afterSelectAll = [...selected].sort();
api.selectAllVisible(selected, ["t_b", "t_c"]);
out.afterSecondSelectAll = [...selected].sort();
out.selectedForSubmit = api.visibleSelectedIds(selected, ["t_b", "t_c"]).sort();

let mixed = new Set(["t_a", "t_b"]);
api.selectAllVisible(mixed, ["t_b", "t_c"]);
out.mixedAfterSelectAll = [...mixed].sort();
out.mixedSelectedForSubmit = api.visibleSelectedIds(mixed, ["t_b", "t_c"]).sort();

let stale = new Set(["t_a", "t_b", "t_c"]);
out.staleSelectedForSubmit = api.visibleSelectedIds(stale, ["t_b", "t_c"]).sort();
console.log(JSON.stringify(out));
"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "selection_logic_test.js"
            path.write_text(script, encoding="utf-8")
            completed = subprocess.run(
                [node, str(path), str(APP_JS)], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        out = json.loads(completed.stdout)
        # Hiding the previously selected A clears it instead of keeping a hidden choice.
        self.assertEqual(out["afterPrune"], [])
        # 全选当前 adds only visible IDs; a second click on an all-visible selection must not clear it.
        self.assertEqual(out["afterSelectAll"], ["t_b", "t_c"])
        self.assertEqual(out["afterSecondSelectAll"], ["t_b", "t_c"])
        # Even with 2 selected (one hidden) and 2 visible boxes, select-all ends at the visible IDs.
        self.assertEqual(out["mixedAfterSelectAll"], ["t_b", "t_c"])
        self.assertEqual(out["mixedSelectedForSubmit"], ["t_b", "t_c"])
        self.assertEqual(out["selectedForSubmit"], ["t_b", "t_c"])
        self.assertEqual(out["staleSelectedForSubmit"], ["t_b", "t_c"])

    def test_app_wires_visible_only_selection_and_edit_id_undo(self):
        js = self.app_js
        # Selection is pruned after every render and before bulk counting/submitting.
        self.assertIn("pruneSelectionToVisible(state.selectedTasks, renderedSelectableIds());", js)
        self.assertIn("visibleSelectedIds(state.selectedTasks, renderedSelectableIds())", js)
        self.assertIn("selectAllVisible(state.selectedTasks, renderedSelectableIds());", js)
        # 全选当前 must no longer compare counts or clear the selection.
        self.assertNotIn("selectedOpenTasks().length === boxes.length", js)
        # Undo is tied to the edit id returned by this save, and a no-op save has no undo toast.
        self.assertIn("if (!result.changed || result.edit_id == null)", js)
        self.assertIn("edit_id: result.edit_id", js)
        self.assertIn("edit_id: result.edit_id,", js)


if __name__ == "__main__":
    unittest.main()
