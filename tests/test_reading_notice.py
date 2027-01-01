"""Isolated checks. No real window or user input is needed by these tests."""
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from notice_app import wechat_screen
from notice_app.reading_art import PALETTES, render_notice
from notice_app.reading_notice import ReadingNotice, placement, HEIGHT, WIDTH


class TestReadingNotice(unittest.TestCase):
    def test_all_themes_are_distinct_and_update_on_retry(self):
        images = set()
        for theme in PALETTES:
            first = render_notice(theme, 1, 10)
            self.assertEqual(first.size, (WIDTH, HEIGHT))
            self.assertNotEqual(first.tobytes(), render_notice(theme, 1, 10, True).tobytes())
            self.assertNotEqual(first.tobytes(), render_notice(theme, 2, 10).tobytes())
            images.add(first.crop((0, 0, HEIGHT, HEIGHT)).tobytes())
        self.assertEqual(len(images), 7)

    def test_work_area_respects_negative_origin_taskbar_and_scaling(self):
        for work in [(0,0,1366,728),(-1920,-600,0,440),(3840,0,7680,2088),(0,40,800,600)]:
            left, top, right, bottom = work
            for dpi in [96,120,144,192,240]:
                (x, y), scale = placement(work, dpi)
                w, h = render_notice("orbit", 2, 3, scale=scale).size
                self.assertLessEqual(abs(2*x+w-right-left),1)
                self.assertTrue(left <= x < x+w <= right)
                self.assertTrue(top <= y < y+h <= bottom)

    def test_unavailable_wechat_does_not_show(self):
        screen = wechat_screen.WeChatScreen()
        screen._notice = Mock()
        screen._find_waiting_main = Mock(side_effect=wechat_screen.VisualError("unavailable"))
        with self.assertRaises(wechat_screen.VisualError):
            screen._prepare()
        screen.close()
        screen._notice.show.assert_not_called()
        screen._notice.close.assert_called_once()

    def test_prepare_interrupted_before_focus_still_closes(self):
        screen = wechat_screen.WeChatScreen()
        screen._notice = Mock()
        screen._find_waiting_main = Mock(return_value=123)
        screen._wait_for_user_quiet = Mock(side_effect=wechat_screen.Interrupted())
        work = (0,0,1024,740)
        with patch.object(wechat_screen,"_work_area_for",return_value=work), \
                patch.object(wechat_screen,"win32gui"), self.assertRaises(wechat_screen.Interrupted):
            screen._prepare()
        screen._notice.show.assert_called_once_with(123,work)
        self.assertFalse(screen._prepared)
        screen.close()
        screen._notice.close.assert_called_once()

    def test_close_with_restore_error(self):
        screen = wechat_screen.WeChatScreen()
        screen._notice = Mock()
        screen._restore_read_width = Mock(side_effect=OSError())
        with self.assertRaises(OSError):
            screen.close()
        screen._notice.close.assert_called_once()

    def test_screenshot_retains_both_focus_checks(self):
        screen = wechat_screen.WeChatScreen()
        screen._check_foreground = Mock()
        screen._notice = Mock()
        screen._notice.grab.return_value = Image.new("RGB", (8, 8))
        self.assertEqual(screen._screen().size, (8, 8))
        screen._notice.grab.assert_called_once_with(wechat_screen.ImageGrab.grab)
        self.assertEqual(screen._check_foreground.call_count, 2)

    def test_legacy_grab_releases_pause_after_exception(self):
        notice = ReadingNotice()
        notice._hwnd = 1
        notice._hidden.set()
        def fail():
            self.assertTrue(notice._pause.is_set())
            raise OSError()
        with self.assertRaises(OSError):
            notice.grab(fail)
        self.assertFalse(notice._pause.is_set())
