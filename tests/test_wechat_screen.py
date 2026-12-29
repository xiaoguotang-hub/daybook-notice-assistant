from __future__ import annotations

import ctypes
import unittest

from notice_app import wechat_screen
from notice_app.wechat_screen import OcrLine, group_result_from_ocr, has_search_popup, header_is_group
from notice_app.visual import VisualError


def line(text: str, top: int, left: int = 100) -> OcrLine:
    return OcrLine(text, left, top, left + 200, top + 24)


class TestPointerGuard(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch, Mock
        self.screen = wechat_screen.WeChatScreen()
        self.screen._main = 10
        self.screen._input_tick = 100
        self.screen._input_pos = (50,50)
        self.screen._last_input_tick = Mock(return_value=120)
        self.screen._move_at = Mock(return_value=True)
        self.screen._mouse_button = Mock(return_value=False)
        self.screen._sleep = Mock()
        for name, value in (("GetCursorPos",(58,51)), ("GetForegroundWindow",10), ("IsWindow", True)):
            m = patch.object(wechat_screen.win32gui,name,return_value=value)
            m.start()
            self.addCleanup(m.stop)

    def test_small_drift_waits_and_resumes(self):
        self.screen._check_foreground()
        self.screen._sleep.assert_called_once_with(0.24)
        self.assertEqual(self.screen._input_tick,120)
        self.assertFalse(self.screen._aborted)

    def test_click_or_drag(self):
        self.screen._mouse_button.return_value=True
        with self.assertRaises(wechat_screen.Interrupted):
            self.screen._check_foreground()

    def test_other_input(self):
        self.screen._move_at.return_value=False
        with self.assertRaises(wechat_screen.Interrupted):
            self.screen._check_foreground()

    def test_verified_bottom_skips_redundant_scroll(self):
        from unittest.mock import Mock
        self.screen._verified_bottom = True
        self.screen._scroll = Mock()
        self.screen._input_tick = 120
        self.screen.bottom_if_safe()
        self.screen._scroll.assert_not_called()
        self.screen.older()
        self.assertFalse(self.screen._verified_bottom)
        self.screen.bottom_if_safe()
        self.assertLess(self.screen._scroll.call_args.args[0],0)

    def test_large_move(self):
        wechat_screen.win32gui.GetCursorPos.return_value=(200,50)
        with self.assertRaises(wechat_screen.Interrupted):
            self.screen._check_foreground()

    def test_stop_while_waiting(self):
        self.screen._sleep.side_effect=lambda _: self.screen.cancel()
        with self.assertRaises(wechat_screen.Interrupted):
            self.screen._check_foreground()

    def test_foreground_loss(self):
        wechat_screen.win32gui.GetForegroundWindow.return_value=20
        with self.assertRaises(wechat_screen.Interrupted):
            self.screen._check_foreground()


class TestWechatScreenOcr(unittest.TestCase):
    def test_search_popup_requires_visible_headings(self):
        self.assertTrue(has_search_popup([line("搜 索 网 络 结 果", 157)]))
        self.assertTrue(has_search_popup([line("最 近 在 搜", 200)]))
        self.assertFalse(has_search_popup([line("一 条 普 通 消 息", 400)]))

    def test_group_result_requires_proven_group_section(self):
        lines = [
            line("群 聊", 152, 182),
            line("示 例 积 极 群", 222, 249),
            line("搜 索 网 络 结 果", 295, 183),
            line("示 例 积 极 群", 342, 185),
        ]
        result = group_result_from_ocr(lines, "示例积极群")
        self.assertIsNotNone(result)
        self.assertEqual(result.top, 222)
        self.assertIsNone(group_result_from_ocr([line("示 例 积 极 群", 222)], "示例积极群"))

    def test_multiple_matches_use_topmost_and_header_check_is_the_hard_guard(self):
        lines = [
            line("群 聊", 152),
            line("示 例 积 极 群", 222),
            line("示 例 积 极 群", 250),
            line("搜 索 网 络 结 果", 295),
        ]
        result = group_result_from_ocr(lines, "示例积极群")
        self.assertIsNotNone(result)
        self.assertEqual(result.top, 222)

    def test_most_used_section_is_also_a_group_result_section(self):
        lines = [
            line("最 常 使 用", 152),
            line("示 例 通 知 群", 222),
            line("搜 索 网 络 结 果", 295),
            line("示 例 通 知 群", 342),
        ]
        result = group_result_from_ocr(lines, "示例通知群")
        self.assertIsNotNone(result)
        self.assertEqual(result.top, 222)

    def test_visually_truncated_long_group_name_is_accepted_in_group_section(self):
        lines = [
            line("群 聊", 152),
            line("《 2026 一 2027 学 年 示 例 团 委 理 论 学 “ ·", 222, 236),
            line("搜 索 网 络 结 果", 295),
        ]
        result = group_result_from_ocr(lines, "2026-2027学年示例团委理论学习部")
        self.assertIsNotNone(result)
        self.assertEqual(result.top, 222)
        self.assertIsNone(group_result_from_ocr(lines, "2026-2027学年示例团委实践部"))

    def test_missing_network_separator_does_not_make_web_duplicate_ambiguous(self):
        # Real OCR sometimes misses the small 搜索网络结果 separator; the
        # web-search suggestion below repeats the group name. Only the local
        # block right below the section heading is a group result.
        lines = [
            line("最 常 使 用", 152),
            line("示 例 团 建 交 流 群", 222),
            line("示 例 团 建 交 流 群", 492),
        ]
        result = group_result_from_ocr(lines, "示例团建交流群")
        self.assertIsNotNone(result)
        self.assertEqual(result.top, 222)

    def test_short_group_name_tolerates_one_ocr_character_inside_group_section(self):
        lines = [line("群 聊", 152), line("示 例 小 君", 222), line("搜 索 网 络 结 果", 295)]
        result = group_result_from_ocr(lines, "示例小群")
        self.assertIsNotNone(result)
        self.assertEqual(result.top, 222)
        self.assertIsNone(group_result_from_ocr([line("示 例 小 君", 222)], "示例小群"))
        self.assertIsNone(group_result_from_ocr(
            [line("群 聊", 152), line("另 例 小 群", 222), line("搜 索 网 络 结 果", 295)], "示例小群"))

    def test_short_group_name_with_member_count_suffix_is_accepted(self):
        lines = [line("群 聊", 152), line("示 例 小 群（3）", 222), line("搜 索 网 络 结 果", 295)]
        result = group_result_from_ocr(lines, "示例小群")
        self.assertIsNotNone(result)
        self.assertEqual(result.top, 222)

    def test_highlighted_row_with_leading_ocr_noise_is_accepted(self):
        # Small-screen green search highlights can make OCR prepend one or two
        # characters from the icon/highlight; the full group name is still read.
        for candidate in ("是 和 示 例 聊 吧", "过 是 示 例 聊 吧"):
            lines = [line("群 聊", 152), line(candidate, 222), line("聊 天 记 录", 295)]
            result = group_result_from_ocr(lines, "示例聊吧")
            self.assertIsNotNone(result, candidate)
            self.assertEqual(result.top, 222)
        noisy = [line("群 聊", 152), line("这 并 不 是 示 例 聊 吧 啊 啊 啊", 222), line("聊 天 记 录", 295)]
        self.assertIsNone(group_result_from_ocr(noisy, "示例聊吧"))

    def test_input_struct_matches_windows_x64_layout(self):
        self.assertEqual(ctypes.sizeof(wechat_screen._Input), 40)
        self.assertEqual(list(wechat_screen._unicode_units("积a")), [ord("积"), ord("a")])

    def test_header_accepts_name_and_member_count_split_by_ocr(self):
        self.assertTrue(header_is_group(["示 例 团 建 交 流 群", "（ 45 ）"], "示例团建交流群"))
        self.assertTrue(header_is_group(["示 例 团 建 交 流 群 （ 45 ）"], "示例团建交流群"))
        self.assertFalse(header_is_group(["示 例 团 建 交 流 群"], "示例团建交流群"))
        self.assertFalse(header_is_group(["示 例 团 建 交 流 群 （ 45 ）"], "示例团建"))


if __name__ == "__main__":
    unittest.main()
