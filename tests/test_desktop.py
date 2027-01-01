from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from notice_app import desktop


class FakeScreen:
    def __init__(self, width=2560, height=1440, scale=1.5):
        self.width = width
        self.height = height
        self.scale = scale


class FakeEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


class FakeWindow:
    def __init__(self):
        self.events = types.SimpleNamespace(closing=FakeEvent())

    def show(self):
        pass

    def restore(self):
        pass

    def hide(self):
        pass

    def destroy(self):
        pass


class TestDesktopWindow(unittest.TestCase):
    def test_colorref_maps_theme_colors_to_windows_bgr(self):
        self.assertEqual(desktop._colorref("#f3f2ee"), 0x00EEF2F3)
        self.assertEqual(desktop._colorref("#111412"), 0x00121411)
        self.assertEqual(desktop._colorref("#193bed"), 0x00ED3B19)
        self.assertEqual(desktop._colorref("#ffffff"), 0x00FFFFFF)
        self.assertIsNone(desktop._colorref("not-a-color"))

    def test_titlebar_api_rejects_invalid_colors(self):
        api = desktop.TitlebarApi()
        self.assertFalse(api.set_titlebar_theme("rhine", "bad", "#0a100f", "#cfd1ca"))

    def test_shell_bridge_listens_to_theme_event_and_pywebview(self):
        root = Path(__file__).resolve().parent.parent
        script = (root / "notice_app" / "web" / "desktop-shell.js").read_text(encoding="utf-8")
        self.assertIn("notice-theme", script)
        self.assertIn("pywebviewready", script)
        self.assertIn("set_titlebar_theme", script)
        self.assertIn("--masthead-bg", script)
        self.assertIn("--masthead-ink", script)

    def test_adaptive_window_size_fits_screen(self):
        module = types.SimpleNamespace(screens=[FakeScreen()])
        width, height, minimum = desktop._window_size(module)
        self.assertEqual((width, height), (1320, 825))
        self.assertEqual(minimum, (960, 620))
        small = types.SimpleNamespace(screens=[FakeScreen(1366, 768, 1.0)])
        width, height, minimum = desktop._window_size(small)
        self.assertEqual((width, height), (1229, 660))
        self.assertEqual(minimum, (960, 620))

    def test_ensure_service_attaches_to_running_daemon(self):
        with patch.object(desktop, "_health", return_value={"service": "notice-assistant"}):
            with patch.object(desktop, "_spawn_daemon") as spawn:
                ready, child = desktop.ensure_service(8765)
        self.assertTrue(ready)
        self.assertIsNone(child)
        spawn.assert_not_called()

    def test_ensure_service_spawns_and_waits_for_health(self):
        child = MagicMock()
        child.poll.return_value = None
        with patch.object(desktop, "_health", side_effect=[None, {"service": "notice-assistant"}]):
            with patch.object(desktop, "_spawn_daemon", return_value=child) as spawn:
                with patch.object(desktop.time, "sleep"):
                    ready, got = desktop.ensure_service(8765)
        self.assertTrue(ready)
        self.assertIs(got, child)
        spawn.assert_called_once_with(8765)

    def test_run_desktop_uses_webview_window_with_persistent_storage(self):
        fake_webview = types.ModuleType("webview")
        fake_webview.screens = [FakeScreen()]
        fake_window = FakeWindow()
        fake_webview.create_window = MagicMock(return_value=fake_window)
        fake_webview.start = MagicMock()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(sys.modules, {"webview": fake_webview}):
                with patch.object(desktop, "PROJECT_ROOT", Path(tmp)):
                    with patch.object(desktop.os, "chdir"):
                        with patch.object(desktop, "_focus_existing_window", return_value=False):
                            with patch.object(desktop, "_health", return_value={"service": "notice-assistant"}):
                                with patch.object(desktop, "_set_app_user_model_id"):
                                    with patch.object(desktop, "_setup_logging"):
                                        with patch.object(desktop, "_apply_native_chrome_when_ready"):
                                            with patch("notice_app.cli._load_environment"):
                                                with patch("notice_app.tray.TrayController") as tray_cls:
                                                    with patch.object(desktop, "_shutdown_daemon") as shutdown:
                                                        code = desktop.run_desktop()
        self.assertEqual(code, 0)
        self.assertEqual(len(fake_window.events.closing.handlers), 1)
        self.assertTrue(tray_cls.return_value.start.called)
        self.assertTrue(tray_cls.return_value.stop.called)
        shutdown.assert_called_once_with(8765, None)
        args, kwargs = fake_webview.create_window.call_args
        self.assertEqual(args[0], desktop.WINDOW_TITLE)
        self.assertEqual(args[1], "http://127.0.0.1:8765/")
        self.assertEqual((kwargs["width"], kwargs["height"]), (1320, 825))
        self.assertTrue(kwargs["resizable"])
        start_args, start_kwargs = fake_webview.start.call_args
        self.assertFalse(start_kwargs["private_mode"])
        self.assertTrue(start_kwargs["storage_path"].endswith(str(Path("data") / "webview")))
        self.assertTrue(start_kwargs["icon"].endswith("daybook.ico"))

    def test_frozen_chinese_install_path_opens_local_browser_without_webview(self):
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(desktop, "PROJECT_ROOT", Path(r"C:\安装 目录\DAYBOOK")), \
                patch.object(desktop.os, "chdir"), patch.object(desktop, "_setup_logging"), \
                patch.object(desktop, "_focus_existing_window", return_value=False), \
                patch("notice_app.cli._load_environment"), patch.object(desktop, "_port", return_value=18881), \
                patch.object(desktop, "_health", return_value={"service": "notice-assistant"}), \
                patch.dict(sys.modules, {"webview": None}), patch.object(desktop, "_message_box") as box, \
                patch("webbrowser.open", return_value=True) as launch, self.assertLogs(desktop.LOG):
            self.assertEqual(desktop.run_desktop(), 0)
        launch.assert_called_once_with("http://127.0.0.1:18881/?mode=browser")
        box.assert_not_called()


if __name__ == "__main__":
    unittest.main()
