from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "notice_app" / "web"


class TestPlannerWebStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = (WEB / "index.html").read_text(encoding="utf-8")
        cls.js = (WEB / "planner.js").read_text(encoding="utf-8")
        cls.css = (WEB / "planner.css").read_text(encoding="utf-8")
        cls.app_js = (WEB / "app.js").read_text(encoding="utf-8")

    def test_index_loads_new_assets_and_exposes_homepage_entry_and_dialog(self):
        self.assertIn('<link rel="stylesheet" href="/assets/planner.css">', self.index)
        self.assertIn('<script src="/assets/planner.js"></script>', self.index)
        self.assertLess(self.index.index('/assets/app.js'), self.index.index('/assets/planner.js'))
        self.assertIn('id="planner-entry"', self.index)
        self.assertIn('id="planner-dialog"', self.index)
        for required_id in (
            "planner-entry-open",
            "planner-entry-sample",
            "planner-mode-real",
            "planner-mode-sample",
            "planner-stop-range",
            "planner-stop-time",
            "planner-comparison",
            "planner-why",
            "planner-sources",
            "planner-windows",
            "planner-missing",
            "planner-setup",
            "planner-repair",
        ):
            self.assertIn(f'id="{required_id}"', self.index, required_id)
        # Existing app wiring must remain intact.
        self.assertIn('<script src="/assets/app.js"></script>', self.index)
        self.assertIn('id="briefing"', self.index)
        self.assertIn('id="capacity-panel"', self.index)

    def test_every_literal_js_element_id_exists_in_index(self):
        index_ids = set(re.findall(r'\bid="([^"]+)"', self.index))
        referenced = set(re.findall(r'\bbyId\("([^"]+)"\)', self.js))
        referenced |= set(re.findall(r'\$\("([^"]+)"\)', self.js))
        self.assertGreater(len(referenced), 20)
        # The top-bar trigger is inserted by planner.js only after it loads,
        # so the old running server never shows a dead button.  M2 editors and
        # candidate cards are also built dynamically here, without touching
        # index.html, and must assign their IDs explicitly.
        dynamic_ids = set(re.findall(r'\.id\s*=\s*"([^"]+)"', self.js)) | {"open-planner"}
        self.assertGreaterEqual(len(dynamic_ids), 16)
        self.assertEqual(sorted(referenced - index_ids - dynamic_ids), [])
        self.assertIn('button.id = "open-planner"', self.js)

    def test_js_is_textcontent_only_and_has_no_write_or_sync_calls(self):
        code_without_comments = re.sub(r"/\*.*?\*/", "", self.js, flags=re.S)
        code_without_comments = re.sub(r"^\s*//.*$", "", code_without_comments, flags=re.M)
        self.assertNotRegex(code_without_comments, r"\.innerHTML\s*=")
        self.assertNotRegex(code_without_comments, r"\.outerHTML\s*=")
        self.assertNotIn("insertAdjacentHTML", code_without_comments)
        self.assertNotIn("document.write", code_without_comments)
        self.assertNotIn("eval(", code_without_comments)
        self.assertIn("textContent", self.js)
        self.assertIn("createElement", self.js)
        # Only read-only planner endpoints may be called by the new UI; the PDF
        # endpoints parse an uploaded timetable in memory and write nothing.
        fetch_targets = set(re.findall(r'fetch\("([^"]+)"', self.js))
        self.assertEqual(fetch_targets, {"/api/planner/context?days=7", "/api/planner/timetable/ai", "/api/planner/timetable/pdf", "/api/planner/preview"})
        for forbidden in (
            "/api/tasks",
            "/api/sync",
            "/api/planner/apply",
            "/api/planner/undo",
            "/api/planner/progress",
            "/api/reminders",
            "/api/wechat",
        ):
            self.assertNotIn(forbidden, self.js)
        # No sample answers may be hardcoded in the browser: verdicts come from
        # the server's solver-derived explanation.
        for answer in ("20:15", "21:15", "19:15", "至少还差"):
            self.assertNotIn(answer, self.js)

    def test_slider_keyboard_time_inputs_and_local_draft_are_present(self):
        self.assertIn('id="planner-stop-range" type="range"', self.index)
        self.assertIn('max="1439" step="1"', self.index)
        self.assertIn('max="23:59"', self.index)
        self.assertIn('planner-extend-tonight', self.index)
        self.assertIn('nextStopMinute', self.js)
        self.assertIn('id="planner-stop-time" type="time"', self.index)
        self.assertIn('id="planner-stop-date" type="date"', self.index)
        self.assertIn("STORE_KEY", self.js)
        self.assertIn("localStorage.getItem", self.js)
        self.assertIn("localStorage.setItem", self.js)
        self.assertIn("schedulePreview", self.js)
        self.assertIn("AbortController", self.js)
        self.assertIn("seq !== previewSeq", self.js)
        self.assertIn("setStaleBanner", self.js)
        self.assertIn("有新通知或任务变化", self.js)
        self.assertIn("重新比较", self.js)
        self.assertIn("input", self.js)
        self.assertIn('addEventListener("change"', self.js)
        self.assertIn("draft.availability", self.js)
        self.assertIn("draft.durations", self.js)

    def test_css_is_scoped_responsive_and_has_no_external_imports(self):
        self.assertIn(".planner-entry", self.css)
        self.assertIn(".planner-dialog", self.css)
        self.assertIn(".planner-block--late", self.css)
        self.assertIn("repeating-linear-gradient", self.css)
        self.assertIn("@media (max-width: 660px)", self.css)
        self.assertIn("@media (max-width: 480px)", self.css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", self.css)
        self.assertNotIn("@import", self.css)
        self.assertNotIn("http://", self.css)
        self.assertNotIn("https://", self.css)
        self.assertNotIn("body {", self.css)  # do not restyle the existing page globally

    def test_node_syntax_check_for_planner_and_existing_app(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node 不在 PATH；仍已做静态断言")
        for filename in ("planner.js", "app.js"):
            completed = subprocess.run(
                [node, "--check", str(WEB / filename)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            self.assertEqual(completed.returncode, 0, filename + ": " + completed.stderr)

    def test_no_regression_to_existing_app_js_markers(self):
        # The planner is a separate file; the existing app script is untouched
        # by this feature.  Keep a cheap guard that the read-only page still has
        # its original state-refresh wiring and dialogs.
        self.assertIn("refreshState", self.app_js)
        self.assertIn("renderBriefing", self.app_js)
        for legacy_id in ("briefing", "task-list", "settings-dialog", "manual-dialog"):
            self.assertIn(f'id="{legacy_id}"', self.index)


if __name__ == "__main__":
    unittest.main()
