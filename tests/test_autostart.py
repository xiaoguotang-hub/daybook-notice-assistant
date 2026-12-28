from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from notice_app import autostart


class TestAutostartInfo(unittest.TestCase):
    def test_marker_is_used_when_task_query_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            with patch.object(autostart, "DATA_DIR", data_dir), patch.object(
                autostart, "MARKER", data_dir / "autostart-installed.json"
            ), patch.object(autostart, "query_task", return_value={"installed": False}):
                autostart._write_marker("NoticeAssistant")
                info = autostart.autostart_info()
        self.assertTrue(info["installed"])
        self.assertEqual(info["task_name"], "NoticeAssistant")
        self.assertIn("登记", info["detail"])

    def test_live_task_query_wins_over_marker(self):
        with patch.object(
            autostart,
            "query_task",
            return_value={"installed": True, "state": "Running", "last_result": 0},
        ):
            info = autostart.autostart_info()
        self.assertTrue(info["installed"])
        self.assertEqual(info["state"], "Running")
        self.assertIn("运行中", info["detail"])


if __name__ == "__main__":
    unittest.main()

