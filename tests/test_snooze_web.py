"""Static regression checks for the #05 snooze dialog (short presets/custom time)."""
from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "notice_app" / "web"


class SnoozeWebStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app_js = (WEB / "app.js").read_text(encoding="utf-8")
        cls.index = (WEB / "index.html").read_text(encoding="utf-8")
        cls.css = (WEB / "app.css").read_text(encoding="utf-8")

    def test_snooze_dialog_offers_short_presets_and_custom_time(self):
        for marker in (
            "snooze-dialog",
            "snooze-presets",
            "data-snooze-minutes",
            'id: "snooze-at"',
            "SNOOZE_PRESETS",
            "10 分钟后",
            "30 分钟后",
            "1 小时后",
            "4 小时后",
            "24 小时后",
            "自定义恢复时间",
            "按此时间稍后",
        ):
            self.assertIn(marker, self.app_js, marker)

    def test_actual_resume_time_is_shown_from_server_limit(self):
        self.assertIn("snooze_limit", self.app_js)
        self.assertIn("实际恢复时间", self.app_js)
        self.assertIn("snoozeActualMs", self.app_js)
        # Single and batch both open the chooser and display the returned time.
        self.assertIn("openSnoozeDialog([taskId])", self.app_js)
        self.assertIn("openSnoozeDialog(ids, true)", self.app_js)
        self.assertIn("snoozeBulk", self.app_js)
        self.assertIn('els.bulkSnooze.addEventListener("click"', self.app_js)
        self.assertNotIn('runTaskAction(taskId, "snooze", { hours: 24 })', self.app_js)
        self.assertNotIn('[els.bulkSnooze, "snooze"]', self.app_js)
        self.assertIn("result.snoozed", self.app_js)

    def test_bulk_button_opens_chooser_instead_of_24_hours(self):
        self.assertNotIn("稍后 24 小时</button>", self.index)
        self.assertIn('id="bulk-snooze"', self.index)

    def test_snooze_presets_have_layout_and_js_still_parses(self):
        self.assertIn(".snooze-presets", self.css)
        node = shutil.which("node")
        if not node:
            self.skipTest("node 不在 PATH；仍已做静态断言")
        completed = subprocess.run(
            [node, "--check", str(WEB / "app.js")],
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main()
