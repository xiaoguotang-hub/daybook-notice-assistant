"""Regressions for DEVELOPMENT_LOG #12 (PDF timetable diff) and #13 (draft sync).

The diff/merge logic lives in notice_app/web/planner.js (browser IIFE).  The
dependency-free Node suite loads it in a vm sandbox through the explicit
__PLANNER_TEST_API__ seam and exercises the pure diff/merge/keeper functions.
tests/e2e/pdfdraft_ui_e2e.mjs drives the same behaviour through real headless
Edge tabs against an isolated temp demo server (run manually; see that file).
"""
from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "notice_app" / "web" / "planner.js"
CSS = ROOT / "notice_app" / "web" / "planner.css"
NODE_TEST = ROOT / "tests" / "js" / "planner_sync.test.mjs"


class PlannerDraftSyncNodeTests(unittest.TestCase):
    def test_node_regression_suite(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not on PATH")
        completed = subprocess.run(
            [node, "--test", str(NODE_TEST)],
            cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
        output = completed.stdout + "\n" + completed.stderr
        self.assertEqual(completed.returncode, 0, output[-8000:])
        self.assertIn("fail 0", completed.stdout, output[-2000:])
        self.assertGreaterEqual(completed.stdout.count("✔"), 10, output[-2000:])

    def test_planner_js_contains_content_diff_and_revision_conflict_paths(self):
        js = JS.read_text(encoding="utf-8")
        for marker in (
            "function diffPdfTimetable(",
            "function applyPdfTimetableDiff(",
            "function pdfChangedFields(",
            "manual_override",
            "pdfConfirmPending",
            "planner-m2-pdf-confirm",
            "function createDraftKeeper(",
            "function threeWayMerge(",
            "function syncDraftFromStorage(",
            'addEventListener("storage"',
            "draftConflictAction",
            "planner-draft-conflict",
            "_rev",
        ):
            self.assertIn(marker, js, marker)
        # Existing safety guards must remain true.
        self.assertNotIn(".innerHTML", js)
        self.assertIn('const STORE_KEY = "notice_assistant.planner.draft.v1"', js)
        self.assertIn("localStorage.getItem", js)
        self.assertIn("localStorage.setItem", js)
        # The old id-only add path (skip same-id rules) must be gone.
        self.assertNotIn("if (!raw || typeof raw !== \"object\" || !raw.id || ids.has(raw.id)) continue;", js)
        self.assertNotIn("missing === 0 && previewRules.length ? \"已加入本次 PDF 课表 · \"", js)

    def test_pdf_diff_and_conflict_controls_have_scoped_styles(self):
        css = CSS.read_text(encoding="utf-8")
        for selector in (".planner-m2-pdf-diff-list", ".planner-m2-pdf-confirm", ".planner-draft-conflict__info"):
            self.assertIn(selector, css, selector)


if __name__ == "__main__":
    unittest.main()
