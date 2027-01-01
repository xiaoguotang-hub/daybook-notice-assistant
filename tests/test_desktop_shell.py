from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from notice_app import desktop, desktop_preferences
from notice_app.tray import TrayController
from tests import test_server


class DesktopProcessHelpers(unittest.TestCase):
    def test_missing_native_view_keeps_service_only_for_open_browser(self):
        import sys
        for opened in (True, False):
            with patch.object(desktop, "_setup_logging"), patch.object(desktop.os, "chdir"), \
                    patch("notice_app.cli._load_environment"), patch.object(desktop, "_port", return_value=18880), \
                    patch.object(desktop, "_focus_existing_window", return_value=False), \
                    patch.object(desktop, "_health", return_value=None), \
                    patch.object(desktop, "ensure_service", return_value=(True, "child")), \
                    patch.dict(sys.modules, {"webview": None}), patch.object(desktop, "_message_box"), \
                    patch.object(desktop, "_shutdown_daemon") as shutdown, \
                    patch("webbrowser.open", return_value=opened) as launch, self.assertLogs(desktop.LOG):
                self.assertEqual(desktop.run_desktop(), 0 if opened else 1)
                launch.assert_called_once_with("http://127.0.0.1:18880/?mode=browser")
                self.assertEqual(shutdown.call_count, 0 if opened else 1)

    def test_exit_does_not_terminate_unrelated_port_owner(self):
        with patch.object(desktop, "_health", return_value=None), patch.object(
            desktop, "_request_service_shutdown"
        ) as request, patch.object(desktop, "_listening_pids", return_value={123}) as lookup:
            desktop._shutdown_daemon(8765)
            request.assert_not_called()
            lookup.assert_not_called()

    def test_pid_alive_and_listening_pids_helpers_work(self):
        from notice_app import desktop

        self.assertTrue(desktop._pid_alive(os.getpid()))
        self.assertFalse(desktop._pid_alive(0))
        self.assertIsInstance(desktop._listening_pids(1), set)

    def test_close_action_resolution_and_remember(self):
        from notice_app import desktop

        self.assertEqual(desktop._resolve_close_action(
            {"close_action": "tray", "show_tray": True}, tray_available=False), "exit")
        self.assertEqual(desktop._resolve_close_action(
            {"close_action": "tray", "show_tray": False}, tray_available=True), "exit")
        self.assertEqual(desktop._resolve_close_action(
            {"close_action": "tray", "show_tray": True}, tray_available=True), "tray")
        self.assertEqual(desktop._resolve_close_action(
            {"close_action": "exit", "show_tray": True}, tray_available=True), "exit")
        saved = []
        self.assertEqual(desktop._resolve_close_action(
            {"close_action": "ask", "show_tray": True}, tray_available=True,
            ask=lambda: ("tray", True), save=lambda value: saved.append(value)), "tray")
        self.assertEqual(saved, [{"close_action": "tray"}])
        self.assertIsNone(desktop._resolve_close_action(
            {"close_action": "ask", "show_tray": True}, tray_available=True,
            ask=lambda: (None, False), save=lambda value: saved.append(value)))
        self.assertEqual(saved, [{"close_action": "tray"}])


class DesktopPreferencesTests(unittest.TestCase):
    def test_defaults_and_round_trip(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config" / "desktop-preferences.json"
            self.assertEqual(desktop_preferences.load_preferences(path),
                             {"close_action": "ask", "show_tray": True, "planner_enabled": False, "tutorial_finished": False})
            saved = desktop_preferences.save_preferences(
                {"close_action": "tray", "show_tray": False}, path)
            self.assertEqual(saved, {"close_action": "tray", "show_tray": False, "planner_enabled": False, "tutorial_finished": False})
            self.assertEqual(desktop_preferences.load_preferences(path), saved)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), saved)

    def test_invalid_values_are_rejected_and_corrupt_file_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "desktop-preferences.json"
            for updates in ({"close_action": "bad"}, {"show_tray": "yes"}, {"surprise": 1}):
                with self.assertRaises(ValueError):
                    desktop_preferences.save_preferences(updates, path)
            path.write_text('{"planner_enabled":"yes","show_tray":false}', encoding="utf-8")
            self.assertEqual(desktop_preferences.load_preferences(path),
                             {"close_action": "ask", "show_tray": False, "planner_enabled": False, "tutorial_finished": False})
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(desktop_preferences.load_preferences(path),
                             {"close_action": "ask", "show_tray": True, "planner_enabled": False, "tutorial_finished": False})


class DesktopPreferencesApi(unittest.TestCase):
    def setUp(self):
        test_server.TestServer.setUp(self)
        self.prefs_path = Path(self._tmp.name) / "config" / "desktop-preferences.json"
        patcher = patch.object(desktop_preferences, "PREFS_PATH", self.prefs_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(test_server.TestServer.tearDown, self)

    def test_planner_opt_in_preserves_legacy_window_settings(self):
        self.prefs_path.parent.mkdir(parents=True, exist_ok=True)
        self.prefs_path.write_text('{"show_tray":false,"close_action":"exit"}', encoding="utf-8")
        self.assertFalse(self.state()["desktop_preferences"]["planner_enabled"])
        endpoint = "/api/desktop/preferences"
        status, result = self.request("POST", endpoint, {"planner_enabled": True})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["preferences"], {
            "close_action": "exit", "show_tray": False, "planner_enabled": True, "tutorial_finished": False,
        })
        for invalid in ("false", 0, 1, None):
            self.assertEqual(self.request("POST", endpoint, {"planner_enabled": invalid})[0], 400)
        self.assertEqual(self.request("POST", endpoint, {"show_tray": True})[0], 200)
        self.assertTrue(self.state()["desktop_preferences"]["planner_enabled"])
        self.assertEqual(self.request("POST", endpoint, {"planner_enabled": False, "tutorial_finished": False})[0], 200)
        self.assertFalse(self.state()["desktop_preferences"]["planner_enabled"])

    def test_tutorial_completion_is_local_and_survives_other_preference_edits(self):
        endpoint = "/api/desktop/preferences"
        self.assertFalse(self.state()["desktop_preferences"]["tutorial_finished"])
        self.assertEqual(self.request("POST", endpoint, {"tutorial_finished": "true"})[0], 400)
        self.assertEqual(self.request("POST", endpoint, {"tutorial_finished": True})[0], 200)
        self.assertEqual(self.request("POST", endpoint, {"show_tray": False})[0], 200)
        self.assertTrue(self.state()["desktop_preferences"]["tutorial_finished"])
        self.assertTrue(desktop_preferences.load_preferences(self.prefs_path)["tutorial_finished"])

    def test_preferences_persist_and_validate_through_http(self):
        status, result = self.request("POST", "/api/desktop/preferences",
                                      {"close_action": "tray", "show_tray": False})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["preferences"], {"close_action": "tray", "show_tray": False, "planner_enabled": False, "tutorial_finished": False})
        self.assertEqual(self.state()["desktop_preferences"],
                         {"close_action": "tray", "show_tray": False, "planner_enabled": False, "tutorial_finished": False})
        self.assertEqual(desktop_preferences.load_preferences(self.prefs_path)["close_action"], "tray")
        status, result = self.request("POST", "/api/desktop/preferences", {"close_action": "bad"})
        self.assertEqual(status, 400)
        self.assertFalse(result["ok"])
        status, result = self.request("POST", "/api/desktop/preferences", {"show_tray": "yes"})
        self.assertEqual(status, 400)
        self.assertEqual(desktop_preferences.load_preferences(self.prefs_path)["close_action"], "tray")

    def request(self, *args, **kwargs):
        return test_server.TestServer.request(self, *args, **kwargs)

    def state(self):
        return test_server.TestServer.state(self)


class HealthAndShutdownApi(unittest.TestCase):
    def setUp(self):
        test_server.TestServer.setUp(self)
        self.addCleanup(test_server.TestServer.tearDown, self)

    def request(self, *args, **kwargs):
        return test_server.TestServer.request(self, *args, **kwargs)

    def test_health_exposes_pid_for_full_exit(self):
        status, result = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(result["pid"], os.getpid())
        self.assertTrue(result["ok"])

    def test_shutdown_stops_the_local_server(self):
        status, result = self.request("POST", "/api/shutdown", {"source": "test"})
        self.assertEqual(status, 200, result)
        self.assertTrue(result["ok"])
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())


class TrayTooltipTests(unittest.TestCase):
    def test_visibility_only_set_after_native_tray_ready(self):
        import sys
        from unittest.mock import MagicMock

        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                backend = MagicMock()
                writes = []

                class Icon:
                    ready = False

                    def run_detached(self, setup):
                        self.ready = True
                        setup(self)

                    @property
                    def visible(self):
                        return bool(writes and writes[-1][1])

                    @visible.setter
                    def visible(self, value):
                        writes.append((self.ready, value))

                    def stop(self):
                        pass

                backend.Icon.return_value = Icon()
                tray = self.controller()
                tray._want_visible = enabled
                with patch.dict(sys.modules, {"pystray": backend}), patch.object(
                    tray, "_poll_loop"
                ), patch("PIL.Image.open"):
                    tray.start()
                    tray.stop()
                self.assertEqual(writes, [(True, enabled)])


    def controller(self):
        return TrayController(8765, open_window=lambda: None, request_exit=lambda: None)

    def test_tooltip_reflects_syncing_error_pending_and_idle(self):
        tray = self.controller()
        self.assertEqual(tray._apply_state({"runtime": {"syncing": True}}), "DAYBOOK · 正在同步…")
        self.assertIn("同步异常", tray._apply_state({"runtime": {"last_error": "boom"}}))
        self.assertEqual(tray._apply_state({"runtime": {}, "tasks": [
            {"user_status": "open", "display_status": "needs_review"},
            {"user_status": "done", "display_status": "needs_review"},
        ]}), "DAYBOOK · 待确认 1 条")
        self.assertTrue(tray._want_visible)
        self.assertEqual(tray._apply_state({"runtime": {}, "tasks": [],
                                            "desktop_preferences": {"show_tray": False}}),
                         "DAYBOOK · 正常待命")
        self.assertFalse(tray._want_visible)


if __name__ == "__main__":
    unittest.main()
