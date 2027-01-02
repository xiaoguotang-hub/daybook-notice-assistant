from __future__ import annotations

import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from notice_app import wechat_screen
from notice_app.wechat_screen import (
    ChatLayout,
    OcrLine,
    _header_anchor_box,
    detect_message_bottom_ratio,
    fit_client_to_work_area,
    wheel_notches_for_visible_lines,
)


class TestWechatLayoutAdaptive(unittest.TestCase):
    def test_wheel_step_scales_with_visible_line_count(self):
        self.assertEqual(wheel_notches_for_visible_lines(11), 3)
        self.assertEqual(wheel_notches_for_visible_lines(8), 2)
        self.assertEqual(wheel_notches_for_visible_lines(25), 7)
        self.assertEqual(wheel_notches_for_visible_lines(100), 16)
        self.assertEqual(wheel_notches_for_visible_lines(0), 16)

    def test_window_geometry_shrinks_to_small_screen_work_area(self):
        x, y, width, height = fit_client_to_work_area(
            2561, 1529, 2583, 1540, (0, 0, 1920, 1040)
        )
        self.assertLessEqual(width, 1920 - 56 - 22)
        self.assertLessEqual(height, 1040 - 56 - 11)
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(x + width + 22, 1920)
        self.assertLessEqual(y + height + 11, 1040)
        self.assertEqual((width, height), (1842, 973))

    def test_window_geometry_keeps_calibrated_cap_on_large_screen(self):
        x, y, width, height = fit_client_to_work_area(
            2561, 1529, 2583, 1540, (0, 0, 3840, 2088)
        )
        self.assertEqual((width, height), (2561, 1529))
        self.assertLessEqual(x + width + 22, 3840)
        self.assertLessEqual(y + height + 11, 2088)

    def test_find_main_window_accepts_localized_wechat_titles(self):
        class FakeWin:
            titles = {1: "微信", 2: "WeChat", 3: "ChatGPT", 4: "Weixin", 5: "微信"}
            rects = {1: (0, 0, 600, 500), 2: (0, 0, 1800, 1100), 3: (0, 0, 3000, 2000),
                     4: (0, 0, 800, 600), 5: (0, 0, 3000, 2000)}
            classes = {1: "Qt51514QWindowIcon", 2: "Qt51514QWindowIcon", 3: "Chrome_WidgetWin_1",
                       4: "Qt51514QWindowIcon", 5: "Chrome_WidgetWin_0"}

            @staticmethod
            def EnumWindows(callback, extra):
                for hwnd in (1, 2, 3, 4, 5):
                    callback(hwnd, extra)

            @staticmethod
            def GetWindowText(hwnd):
                return FakeWin.titles[hwnd]

            @staticmethod
            def GetWindowRect(hwnd):
                return FakeWin.rects[hwnd]

            @staticmethod
            def GetClassName(hwnd):
                return FakeWin.classes[hwnd]

            @staticmethod
            def IsWindowVisible(hwnd):
                return True

        with patch.object(wechat_screen, "win32gui", FakeWin):
            self.assertEqual(wechat_screen.find_main_window(), 2)

    def test_tray_hidden_window_is_not_forced_visible(self):
        screen = wechat_screen.WeChatScreen()
        screen._main = 12
        with patch.object(wechat_screen, "win32gui") as gui:
            gui.IsWindowVisible.return_value = False
            with self.assertRaisesRegex(wechat_screen.VisualError, "系统托盘"):
                screen._show_main()
            gui.ShowWindow.assert_not_called()

    def test_minimized_window_uses_normal_bounds_and_restores(self):
        screen = wechat_screen.WeChatScreen()
        with patch.object(wechat_screen, "win32gui") as gui, patch.object(screen, "_sleep"):
            gui.EnumWindows.side_effect = lambda visit, arg: visit(12, arg)
            gui.GetWindowText.return_value = "微信"
            gui.GetClassName.return_value = "Qt51514QWindowIcon"
            gui.IsWindowVisible.return_value = True
            gui.IsIconic.return_value = True
            gui.GetWindowRect.return_value = (-32000, -32000, -31840, -31972)
            gui.GetWindowPlacement.return_value = (0, 2, (), (), (0, 0, 1200, 800))
            screen._main = wechat_screen.find_main_window()
            self.assertEqual(screen._main, 12)
            screen._show_main()
            gui.ShowWindow.assert_called_once_with(12, wechat_screen.win32con.SW_RESTORE)

    def test_header_anchor_prefers_verified_line(self):
        lines = [
            OcrLine("群聊", 100, 20, 130, 40),
            OcrLine("测试群(23)", 474, 73, 612, 94),
            OcrLine("其他文字", 100, 120, 200, 140),
        ]
        self.assertEqual(_header_anchor_box(lines, "测试群"), (474, 73, 612, 94))

    def test_header_anchor_joins_split_ocr_lines(self):
        lines = [OcrLine("测试群", 474, 73, 560, 94), OcrLine("(23)", 565, 73, 610, 94)]
        self.assertEqual(_header_anchor_box(lines, "测试群"), (474, 73, 610, 94))

    def test_bottom_edge_detector_finds_full_width_input_border(self):
        image = Image.new("RGB", (1200, 1000), (30, 30, 30))
        draw = ImageDraw.Draw(image)
        draw.rectangle([360, 850, 1103, 852], fill=(180, 180, 180))
        ratio = detect_message_bottom_ratio(image, (0, 0, 1200, 1000), 0.865)
        self.assertAlmostEqual(ratio, 0.850, delta=0.012)
        self.assertNotAlmostEqual(ratio, 0.865, places=3)

    def test_bottom_edge_prefers_thin_divider_over_dark_message(self):
        image = Image.new("RGB", (1440, 1032), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((440, 715, 1090, 722), fill="black")
        draw.rectangle((430, 865, 1400, 865), fill=(226,226,226))
        self.assertAlmostEqual(detect_message_bottom_ratio(
            image, (0,0,1440,1032), .865), 864/1032)

    def test_bottom_edge_detector_falls_back_without_line(self):
        image = Image.new("RGB", (1200, 1000), (30, 30, 30))
        self.assertEqual(detect_message_bottom_ratio(image, (0, 0, 1200, 1000), 0.865), 0.865)

    def test_calibrate_layout_learns_header_left_top_and_input_bottom(self):
        screen = wechat_screen.WeChatScreen()
        screen._last_header_ocr_lines = [OcrLine("测试群(23)", 400, 60, 540, 84)]
        image = Image.new("RGB", (1920, 1040), (30, 30, 30))
        ImageDraw.Draw(image).rectangle([550, 884, 1700, 886], fill=(180, 180, 180))
        with patch.object(screen, "_client_geometry", return_value=(0, 0, 1920, 1040)):
            self.assertTrue(screen._calibrate_layout_from_header(image, "测试群"))
        self.assertTrue(isinstance(screen._layout, ChatLayout))
        self.assertEqual(screen._layout.source, "screenshot")
        self.assertAlmostEqual(screen._layout.content_left, 400 / 1920 - 0.004, delta=0.002)
        self.assertGreater(screen._layout.content_top, 84 / 1040)
        self.assertLess(screen._layout.content_top, 0.15)
        self.assertAlmostEqual(screen._layout.content_bottom, 884 / 1040, delta=0.01)

    def test_page_retries_with_enhanced_ocr_when_first_pass_empty(self):
        screen = wechat_screen.WeChatScreen()
        screen._main = 1
        screen._stage = "test"
        screen._client_geometry = lambda: (0, 0, 1000, 800)
        screen._screen = lambda: Image.new("RGB", (10, 10), (0, 0, 0))
        screen._header_matches = lambda image, name: True
        screen._last_header_ocr_lines = [OcrLine("测试群(23)", 400, 60, 540, 84)]
        calls = []
        def fake_ocr(image, box, scale=1.0):
            calls.append(scale)
            return [] if len(calls) == 1 else [OcrLine("一条消息", 0, 0, 10, 10)]
        screen._ocr_region = fake_ocr
        with patch.object(screen, "_check_foreground"):
            result = screen.page("测试群")
        self.assertEqual([str(x) for x in result], ["一条消息"])
        self.assertEqual(calls, [1.0, 1.25])

    def test_wait_group_result_merges_heading_and_candidate_across_passes(self):
        screen = wechat_screen.WeChatScreen()
        screen._client_geometry = lambda: (0, 0, 1000, 800)
        screen._screen = lambda: Image.new("RGB", (1000, 800), (30, 30, 30))
        screen._check_foreground = lambda: None
        screen._search_lines = lambda image: [OcrLine("群聊", 10, 20, 40, 40)]
        screen._search_lines_enhanced = lambda image: [OcrLine("示例通知群", 100, 60, 180, 80)]
        screen._ocr_region = lambda image, box, scale=1.0: []
        result = screen._wait_for_group_result("示例通知群", timeout=0.0)
        self.assertIsNotNone(result)
        self.assertEqual(result.text, "示例通知群")

    def test_wait_group_result_combines_sharp_heading_with_other_candidate(self):
        screen = wechat_screen.WeChatScreen()
        screen._client_geometry = lambda: (0, 0, 1000, 800)
        screen._screen = lambda: Image.new("RGB", (1000, 800), (30, 30, 30))
        screen._check_foreground = lambda: None
        screen._search_lines = lambda image: []
        screen._search_lines_enhanced = lambda image: [OcrLine("示例通知群", 100, 60, 180, 80)]
        results = [[], [], [OcrLine("群聊", 10, 20, 40, 40)]]  # wide, wide_enhanced, wide_sharp
        screen._ocr_region = lambda image, box, scale=1.0: results.pop(0) if results else []
        result = screen._wait_for_group_result("示例通知群", timeout=0.0)
        self.assertIsNotNone(result)
        self.assertEqual(result.text, "示例通知群")

    def test_wait_group_result_uses_sharp_normal_search_box(self):
        screen = wechat_screen.WeChatScreen()
        screen._client_geometry = lambda: (0, 0, 1000, 800)
        screen._screen = lambda: Image.new("RGB", (1000, 800), (30, 30, 30))
        screen._check_foreground = lambda: None
        screen._search_lines = lambda image: []
        screen._search_lines_enhanced = lambda image: []
        screen._ocr_region = lambda image, box, scale=1.0: [
            OcrLine("群聊", 10, 20, 40, 40),
            OcrLine("示例通知群", 100, 60, 180, 80),
        ]
        result = screen._wait_for_group_result("示例通知群", timeout=0.0)
        self.assertIsNotNone(result)
        self.assertEqual(result.text, "示例通知群")

    def test_exact_header_and_reflow(self):
        from notice_app.visual import resume_index
        self.assertFalse(wechat_screen.header_is_group(["其他课程群(23)"], "课程群"))
        anchor=["本周课题组会议安排调整", "请大家在周四下午五点之前", "提交课程设计电子稿"]
        wrapped=["本周课题组会议安排调整请大家", "在周四下午五点之前提交课程设计电子稿"]
        self.assertEqual(resume_index(wrapped+["新的内容"],anchor,None),2)
        self.assertIsNone(resume_index(wrapped*2,anchor,None))
        self.assertIsNone(resume_index(wrapped[:-1]+[wrapped[-1]+"变更"],anchor,None))

    def test_sparse_pixel_overlap_requires_other_pixels(self):
        from notice_app.visual import screen_lines
        from PIL import ImageDraw
        s=wechat_screen.WeChatScreen()
        s._box=lambda *args:(0,0,400,300)
        text="十二月三十一日材料力学考试"
        prev=screen_lines([OcrLine(text,40,30,300,52)])
        older=screen_lines([OcrLine(text,40,130,300,152)])
        pane=Image.new("L",(400,300),240)
        draw=ImageDraw.Draw(pane)
        for x in range(30,300,10):
            draw.rectangle((x,100,x+4,120),fill=15)
        s._accepted_pane=((0,0,400,300),pane)
        s._last_page_image=Image.new("L",(400,300),240)
        self.assertFalse(s.pixel_overlap(older,prev))
        s._last_page_image.paste(pane,(0,100))
        self.assertTrue(s.pixel_overlap(older,prev))
        self.assertFalse(s.pixel_overlap(older,prev*2))

    def test_small_step_bridge_never_returns_to_origin(self):
        s=wechat_screen.WeChatScreen()
        s._step=s._remaining_step=s._distance=2
        moves=[]
        s._scroll=moves.append
        s.bridge()
        s.bridge()
        self.assertEqual(moves,[-1])
        self.assertEqual(s._distance,1)

    def test_title_expansion_restores_window(self):
        from unittest.mock import MagicMock
        win=MagicMock()
        win.GetWindowRect.side_effect=[(60,0,1106,777), (60,0,1522,777), (60,0,1522,777)]
        s=wechat_screen.WeChatScreen()
        s._main=1
        s._sleep=lambda _:None
        s._check_foreground=lambda:None
        s._client_geometry=lambda:(71,0,1024,766)
        with patch.object(wechat_screen,"win32gui",win), patch.object(wechat_screen,"_work_area_for",return_value=(0,0,1920,1080)):
            self.assertTrue(s._expand_title())
            s._restore_read_width()
            self.assertEqual(win.SetWindowPos.call_args_list[0].args[2:6],(60,0,1462,777))
            self.assertEqual(win.SetWindowPos.call_args_list[1].args[2:6],(60,0,1046,777))

    def test_header_wide_fallback_covers_small_window_title_and_scales(self):
        screen = wechat_screen.WeChatScreen()
        screen._client_geometry = lambda: (0, 0, 1280, 720)
        seen = {}

        def fake_ocr(image, box, scale=1.0):
            seen["box"] = box
            seen["scale"] = scale
            if box[1] <= 73 and box[3] >= 94:
                return [OcrLine("示 例 通 知 群 （ 29 ）", 486, 73, 638, 94)]
            return []

        screen._ocr_region = fake_ocr
        self.assertTrue(screen._header_ok_wide(Image.new("RGB", (1280, 720)), "示例通知群"))
        self.assertGreater(seen["scale"], 1.0)
        self.assertGreaterEqual(seen["box"][3], 94)


if __name__ == "__main__":
    unittest.main()
