from __future__ import annotations

import unittest
from unittest.mock import patch

from tests import test_server


class AutostartApi(unittest.TestCase):
    """The settings toggle must use the existing CLI logic and report failures."""

    def setUp(self):
        test_server.TestServer.setUp(self)

    def tearDown(self):
        return test_server.TestServer.tearDown(self)

    def request(self, *args, **kwargs):
        return test_server.TestServer.request(self, *args, **kwargs)

    def state(self):
        return test_server.TestServer.state(self)

    def test_enable_uses_existing_autostart_logic_and_updates_state(self):
        info = {"installed": True, "task_name": "NoticeAssistant", "detail": "任务状态：已就绪。"}
        with patch("notice_app.server.autostart.enable_autostart", return_value=(True, "注册成功")) as enable, \
                patch("notice_app.server.autostart.autostart_info", return_value=info):
            status, result = self.request("POST", "/api/autostart", {"action": "enable"})
        self.assertEqual(status, 200, result)
        self.assertTrue(result["ok"])
        self.assertEqual(result["autostart"], info)
        self.assertEqual(enable.call_count, 1)
        self.assertEqual(self.ctx.autostart_info, info)
        self.assertEqual(self.state()["autostart"], info)

    def test_disable_uses_existing_autostart_logic_and_updates_state(self):
        info = {"installed": False, "task_name": "NoticeAssistant"}
        with patch("notice_app.server.autostart.disable_autostart", return_value=(True, "已移除")) as disable, \
                patch("notice_app.server.autostart.autostart_info", return_value=info):
            status, result = self.request("POST", "/api/autostart", {"action": "disable"})
        self.assertEqual(status, 200, result)
        self.assertTrue(result["ok"])
        self.assertEqual(disable.call_count, 1)
        self.assertEqual(self.ctx.autostart_info, info)

    def test_autostart_failure_is_explicit_and_not_silent(self):
        info = {"installed": False, "task_name": "NoticeAssistant", "detail": "查询失败：Access denied"}
        with patch("notice_app.server.autostart.enable_autostart", return_value=(False, "拒绝访问：任务计划被禁用")), \
                patch("notice_app.server.autostart.autostart_info", return_value=info):
            status, result = self.request("POST", "/api/autostart", {"action": "enable"})
        self.assertEqual(status, 409, result)
        self.assertFalse(result["ok"])
        self.assertIn("任务计划被禁用", result["error"])
        self.assertEqual(self.ctx.autostart_info, info)

    def test_autostart_rejects_unknown_action(self):
        with patch("notice_app.server.autostart.enable_autostart") as enable, \
                patch("notice_app.server.autostart.disable_autostart") as disable:
            status, result = self.request("POST", "/api/autostart", {"action": "launch-forever"})
        self.assertEqual(status, 400)
        self.assertFalse(result["ok"])
        self.assertEqual(enable.call_count, 0)
        self.assertEqual(disable.call_count, 0)


if __name__ == "__main__":
    unittest.main()
