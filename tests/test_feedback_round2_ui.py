from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "notice_app" / "web"


class FeedbackRoundTwoUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = (WEB / "index.html").read_text(encoding="utf-8")
        cls.app = (WEB / "app.js").read_text(encoding="utf-8")
        cls.theme = (WEB / "theme.js").read_text(encoding="utf-8")
        cls.ops = (WEB / "ops.css").read_text(encoding="utf-8")

    def test_7_rhine_selected_cell_no_longer_says_selected(self):
        self.assertIn('current && text("今天")', (WEB / "themes" / "rhine.js").read_text(encoding="utf-8"))
        self.assertNotIn("已选", self.theme)

    def test_9_time_and_status_views_are_independent_combined_filters(self):
        self.assertIn('data-time="all"', self.index)
        self.assertLess(self.index.index('data-time="all"'), self.index.index('data-time="today"'))
        self.assertNotIn("快捷视图", self.index)
        self.assertNotIn("filter-status", self.index)
        self.assertNotIn("filter-time", self.index)
        self.assertNotIn("activeTab", self.app)
        self.assertIn("timeRange: \"all\"", self.app)
        self.assertIn("statusView: \"all\"", self.app)
        for label in ("全部日程", "未完成", "已逾期", "重复中", "已完成", "已忽略"):
            self.assertIn(label, self.index)
        self.assertIn("function taskMatchesView", self.app)
        self.assertIn("viewCount(key, state.statusView)", self.app)
        self.assertIn("viewCount(state.timeRange, key)", self.app)

    def test_10_task_card_is_compact_and_feedback_block_removed(self):
        self.assertIn("function buildCoreQuote", self.app)
        self.assertIn("function compactTaskCard", self.app)
        self.assertIn('class: "task-more"', self.app)
        self.assertIn("compactTaskCard(article)", self.app)
        self.assertNotIn("判断反馈", self.app)
        self.assertIn(".task-core-quote", self.ops)
        self.assertIn(".task-list .task-card {min-height: 196px}", self.ops)
        self.assertIn("-webkit-line-clamp: 2", self.ops)

    def test_11_location_strip_and_redundant_home_links_removed(self):
        self.assertNotIn('id="location-strip"', self.index)
        self.assertNotIn("updateLocationIndicator", self.app)
        self.assertNotIn("个人简报", self.app)
        for path in (WEB / "themes").glob("home-*.js"):
            source = path.read_text(encoding="utf-8")
            self.assertNotIn("ctx.openPlanner", source, path.name)
            self.assertNotIn('openTab("week")', source, path.name)
        self.assertIn('$("main").scrollTo', self.app)
        self.assertIn("#main {height:calc(100svh - var(--desk-top, 72px));overflow-y:auto", self.ops)
        self.assertIn("今日简报", self.app)

    def test_8_settings_have_regular_pane_and_autostart_switch_not_web_url(self):
        self.assertIn("常规配置", self.app)
        self.assertNotIn("可修改设置", self.app)
        self.assertNotIn("settings-lead muted", self.app)
        self.assertNotIn("页面地址", self.app)
        self.assertIn("data-autostart-toggle", self.app)
        self.assertIn("/api/autostart", self.app)
        self.assertIn("desktop-pref-options", self.app)
        self.assertIn("窗口与托盘", self.app)
        server = (ROOT / "notice_app" / "server.py").read_text(encoding="utf-8")
        self.assertIn('path == "/api/autostart"', server)
        self.assertIn('path == "/api/desktop/preferences"', server)
        self.assertIn('path == "/api/shutdown"', server)


if __name__ == "__main__":
    unittest.main()
