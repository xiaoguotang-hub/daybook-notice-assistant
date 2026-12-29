from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "notice_app" / "web" / "planner.js"
CSS = ROOT / "notice_app" / "web" / "planner.css"
INDEX = ROOT / "notice_app" / "web" / "index.html"


class TestPlannerM2WebStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = JS.read_text(encoding="utf-8")
        cls.css = CSS.read_text(encoding="utf-8")
        cls.index = INDEX.read_text(encoding="utf-8")

    def test_only_existing_readonly_planner_endpoints_are_fetched(self):
        # M2 assumptions ride the existing preview payload; the one added
        # endpoints only parse an uploaded file in memory for preview (no writes/worker).
        fetch_calls = re.findall(r'fetch\(([^\n]+)', self.js)
        self.assertEqual(
            re.findall(r'fetch\("([^"]+)"', self.js),
        ["/api/planner/context?days=7", "/api/planner/timetable/ai", "/api/planner/timetable/pdf", "/api/planner/preview"],
        )
        for forbidden in ("/api/planner/apply", "/api/planner/undo", "/api/planner/progress", "/api/tasks", "/api/sync", "/api/reminders"):
            self.assertNotIn(forbidden, self.js)
        self.assertNotIn(".innerHTML", self.js)
        self.assertNotIn("innerHTML =", self.js)
        self.assertNotIn("eval(", self.js)
        self.assertNotIn("new Function", self.js)
        self.assertEqual(len(fetch_calls), 4)

    def test_m2_capability_gate_keeps_old_backend_safe(self):
        self.assertIn('context.planner_version === "m2"', self.js)
        self.assertIn("function backendSupportsM2()", self.js)
        self.assertIn("if (!backendSupportsM2()) return {};", self.js)
        self.assertIn("compare_candidates: backendSupportsM2()", self.js)
        self.assertIn("stress: backendSupportsM2()", self.js)
        self.assertIn("if (m2Editor) m2Editor.hidden = draft.mode !== \"real\" || !backendSupportsM2();", self.js)
        # index.html is deliberately untouched: M2 DOM is built by planner.js.
        self.assertNotIn("planner-m2-editor", self.index)
        self.assertNotIn("planner-m2-candidates", self.index)
        self.assertIn('host.after(wrap)', self.js)

    def test_m2_editor_covers_weekly_exam_exceptions_resources_travel_tasks_lock_ics(self):
        for label in (
            "添加周课表规则", "课表例外", "添加资源", "资源可用时段", "添加通勤地点对",
            "工时补录 / 可分块 / 依赖 / 地点 / 资源", "锁定一块工作", "本地 ICS 预览导入",
            "学期第 1 周起始日", "考试周", "单周", "双周", "考试周停", "加入本次临时课表", "移除 ICS",
        ):
            self.assertIn(label, self.js, label)
        for field in ("estimated_minutes", "min_chunk_minutes", "max_chunk_minutes", "max_chunks", "splittable", "depends_on", "locked_blocks", "ics_include", "weekly_classes", "timetable_exceptions", "resource_windows", "travel_times"):
            self.assertIn(field, self.js, field)
        self.assertIn('const STORE_KEY', self.js)
        self.assertIn("localStorage.setItem", self.js)
        self.assertIn("ics_include", self.js)
        ui_script = ROOT / ".runtime" / "planner-m2" / "ui_check_m2.mjs"
        if ui_script.exists():
            self.assertIn("input.files = dt.files", ui_script.read_text(encoding="utf-8"))

    def test_candidate_stress_panels_and_no_adoption_or_write_controls(self):
        for label in (
            "候选方案与压力测试", "两种候选都已独立验算；只用于比较，不采用、不写入。",
            "逐项重新求解，不是成功概率", "还没有周课表规则", "可拆", "继承",
        ):
            self.assertIn(label, self.js, label)
        for forbidden in ("采用方案", "撤销采用", "写入进度", "开始执行"):
            self.assertNotIn(forbidden, self.js)
        self.assertIn("renderCandidatePanel(data)", self.js)
        self.assertIn("stress.scenarios", self.js)
        self.assertIn("candidate_comparison", self.js)
        self.assertEqual(self.js.count('fetch("/api/planner/preview"'), 1)

    def test_no_hardcoded_sample_answers_in_m2_ui(self):
        for hardcoded in ("20:15", "21:15", "19:15", "至少还差"):
            self.assertNotIn(hardcoded, self.js)
        self.assertIn("const explanation = data.explanation || {};", self.js)
        self.assertIn("explanation.headline", self.js)
        self.assertIn("candidate.finish_local", self.js)

    def test_m2_css_has_responsive_cards_editor_and_ics(self):
        for selector in (
            ".planner-candidate-grid", ".planner-candidate-card", ".planner-stress-list",
            ".planner-m2-editor", ".planner-m2-block", ".planner-m2-task-row",
            ".planner-m2-ics-result", ".planner-m2-candidates, .planner-m2-editor, .planner-m2-ics",
        ):
            self.assertIn(selector, self.css, selector)
        self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr))", self.css)
        self.assertGreaterEqual(self.css.count("@media (max-width: 660px)"), 1)

    def test_ui_check_evidence_exists(self):
        result_path = ROOT / ".runtime" / "planner-m2" / "ui-check-result.json"
        if not result_path.exists():
            self.skipTest("UI evidence is generated locally by ui_check_m2.mjs")
        import json

        result = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["passed"], result["total"])
        self.assertGreaterEqual(result["total"], 26)
        self.assertEqual(result["exceptions"], [])
        self.assertEqual(result["consoleErrors"], [])
        for name in ("planner-m2-real.png", "planner-m2-candidates.png", "planner-m2-editor.png", "planner-m2-ics.png", "planner-m2-sample-candidates.png", "planner-m2-mobile.png"):
            path = ROOT / "docs" / "planner-m2" / name
            self.assertTrue(path.exists() and path.stat().st_size > 10000, name)


if __name__ == "__main__":
    unittest.main()
