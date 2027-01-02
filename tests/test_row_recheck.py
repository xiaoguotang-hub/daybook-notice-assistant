"""Offline search-row tests. All images and recognition results are synthetic."""
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from notice_app.wechat_screen import OcrLine, VisualError, WeChatScreen


class SearchRowRecheck(unittest.TestCase):
    def setUp(self):
        # Skip all desktop and DPI initialization. Only analyse an in-memory row.
        self.screen = object.__new__(WeChatScreen)
        self.screen._prepared = False
        self.screen._check_foreground = Mock()
        self.image = Image.new("RGB", (700, 360), "#29292a")
        self.draw = ImageDraw.Draw(self.image)
        self.draw.rectangle((192, 118, 245, 171), fill="#9ab1c1")
        self.draw.rectangle((258, 134, 404, 154), fill="#07c160")
        self.name = "测试示范消息群"
        self.heading = OcrLine("群聊", 192, 65, 234, 82)
        self.hit = OcrLine(self.name, 258, 134, 405, 155)
        self.avatar = OcrLine("-" + self.name, 232, 134, 405, 155)
        self.noisy_end = OcrLine(self.name[:-2] + "8。", 258, 134, 405, 155)
        self.good = (self.name, .99)
        ocr = patch("notice_app.line_ocr.recognize", return_value=self.good)
        self.recognize = ocr.start()
        self.addCleanup(ocr.stop)

    def check(self, *rows):
        return self.screen._checked_result(self.image, [self.heading, self.hit, *rows], self.name)

    def assert_unsafe(self, *rows):
        with self.assertRaises(VisualError) as exc:
            self.check(*rows)
        self.assertEqual(exc.exception.code, "visual_group_not_found")

    def test_clean_row_needs_no_extra_ocr(self):
        self.assertEqual(self.check(), self.hit)
        self.recognize.assert_not_called()

    def test_extra_glyphs_inside_same_box_need_two_exact_reads(self):
        label = self.name[:-2] + "8。" + self.name[-2:]
        self.assertEqual(self.check(OcrLine(label, 258, 134, 405, 155)), self.hit)
        self.assertEqual(self.recognize.call_count, 2)
        self.assert_unsafe(OcrLine(label, 258, 134, 436, 155))

    def test_two_full_row_votes_resolve_noise_only(self):
        for noise in (self.avatar, self.noisy_end):
            with self.subTest(noise=noise.text):
                self.recognize.reset_mock()
                self.assertEqual(self.check(noise), self.hit)
                self.assertEqual(self.recognize.call_count, 2)
                for call in self.recognize.call_args_list:
                    left, top, right, bottom = call.args[1]
                    self.assertGreater(left, 245)
                    self.assertLessEqual(left, self.hit.left)
                    self.assertLessEqual(top, self.hit.top)
                    self.assertGreaterEqual(right, self.hit.right)
                    self.assertGreaterEqual(bottom, self.hit.bottom)

    def test_both_votes_must_be_exact_and_confident(self):
        for noise in (self.avatar, self.noisy_end):
            for bad in ((self.name, .959), (self.name + "2", .99),
                        (self.name[:-1] + "8", .99), ("", 0.)):
                for votes in ([bad, self.good], [self.good, bad]):
                    with self.subTest(noise=noise.text, votes=votes):
                        self.recognize.side_effect = votes
                        self.assert_unsafe(noise)

    def test_frequent_section_accepts_two_exact_votes_at_threshold(self):
        self.heading = OcrLine("最常使用", 192, 65, 276, 82)
        self.recognize.return_value = (self.name, .96)
        self.assertEqual(self.check(self.avatar), self.hit)
        self.assertEqual(self.recognize.call_count, 2)

    def test_conflicts_with_real_class_numbers_are_not_tail_noise(self):
        self.name = "测试示范消息1"
        self.hit = OcrLine(self.name, 258, 134, 405, 155)
        self.recognize.return_value = (self.name, .99)
        self.assert_unsafe(OcrLine("测试示范消息2", 258, 134, 405, 155))
        self.recognize.assert_not_called()

    def test_real_prefix_suffix_or_adjacent_digit_still_blocks(self):
        for row in (OcrLine("大" + self.name, 232, 134, 405, 155),
                    OcrLine("2" + self.name, 232, 134, 405, 155),
                    OcrLine(self.name + "2", 258, 134, 426, 155),
                    OcrLine(self.name + "组", 258, 134, 426, 155),
                    OcrLine("2", 406, 134, 419, 155),
                    OcrLine("A", 245, 134, 257, 155)):
            with self.subTest(row=row.text):
                self.assert_unsafe(row)
                self.assert_unsafe(self.avatar, row)
        self.recognize.assert_not_called()

    def test_avatar_without_blank_gutter_is_not_discarded(self):
        self.draw.rectangle((246, 134, 257, 154), fill="#07c160")
        self.assert_unsafe(self.avatar)
        self.recognize.assert_not_called()

    def test_leading_ideograph_requires_real_icon_geometry_above_and_below(self):
        self.screen._main = 1
        wider = OcrLine("图"+self.name, 232, 134, 405, 155)
        with patch("notice_app.wechat_screen.ctypes.windll.user32.GetDpiForWindow", return_value=144):
            self.assert_unsafe(wider)
            for y in range(119, 170):
                for x in range(225, 246):
                    self.image.putpixel((x,y), (x, y, 20))
            self.assertEqual(self.check(wider), self.hit)
            self.assert_unsafe(OcrLine("2"+self.name, 232, 134, 405, 155))
            self.heading = OcrLine("群聊", 162, 65, 219, 82)
            self.assert_unsafe(wider)

    def test_uniform_ink_to_right_is_not_an_empty_margin(self):
        self.draw.rectangle((405, 134, 425, 154), fill="#07c160")
        self.assert_unsafe(self.noisy_end)
        self.recognize.assert_not_called()

    def year_row(self):
        self.name = "2026-2027学年示例课程项目通知群"
        self.hit = OcrLine(self.name, 258, 134, 596, 155)
        self.draw.rectangle((258, 134, 595, 154), fill="#07c160")
        self.screen._main = 1
        self.recognize.return_value = (self.name, .999)
        dpi = patch("notice_app.wechat_screen.ctypes.windll.user32.GetDpiForWindow", return_value=144)
        dpi.start()
        self.addCleanup(dpi.stop)

    def test_avatar_flat_edge_and_incomplete_year_on_same_row(self):
        self.year_row()
        exact = OcrLine("图" + self.name, 236, 134, 596, 155)
        lost = OcrLine("图" + self.name[:4] + self.name[6:], 235, 134, 596, 155)
        # A solid rectangle alone is insufficient evidence of an icon.
        self.assert_unsafe(exact, lost)
        for y in range(122, 165):
            self.draw.line((201, y, 221, y), fill=(y, 70, 120))
        for heading in ("群聊", "最常使用"):
            self.heading = OcrLine(heading, 192, 65, 262, 82)
            self.recognize.reset_mock()
            self.assertEqual(self.check(exact, lost), self.hit)
            self.assertEqual(self.recognize.call_count, 2)
            for call in self.recognize.call_args_list:
                self.assertGreater(call.args[1][0], 245)
                self.assertGreaterEqual(call.args[1][2], 617)
        self.assert_unsafe(exact, OcrLine("2" + self.name, 236, 134, 596, 155))
        self.assert_unsafe(exact, OcrLine("图" + self.name.replace("2027", "2028"), 235, 134, 596, 155))
        self.draw.rectangle((235, 155, 245, 171), fill="#29292a")
        self.assert_unsafe(exact, lost)

    def test_icon_and_mixed_dots_do_not_override_digits_or_short_prefixes(self):
        self.year_row()
        prefix = self.name[:18]
        visible = prefix + "…"
        self.hit = OcrLine(visible, 258, 134, 596, 155)
        self.recognize.return_value = (visible, .999)
        icon = OcrLine('图' + prefix + ',"', 233, 134, 596, 155)
        number = OcrLine('2' + prefix + '",', 236, 134, 596, 155)
        self.assert_unsafe(icon, number)
        for y in range(122, 165):
            self.draw.line((201, y, 221, y), fill=(y, 70, 120))
        self.assert_unsafe(number)
        self.assert_unsafe(icon, OcrLine('2' + prefix + '",', 258, 134, 596, 155))
        self.assert_unsafe(icon, OcrLine('2' + prefix + '2.', 236, 134, 596, 155))
        self.assert_unsafe(icon, OcrLine('2' + prefix.replace("2027", "2028") + '…', 236, 134, 596, 155))
        self.recognize.reset_mock()
        self.assertEqual(self.check(icon, number), self.hit)
        self.assertEqual(self.recognize.call_count, 2)
        for bad in (prefix, prefix[:-1] + '…', prefix + ',"', prefix + '3…'):
            self.recognize.side_effect = [(visible, .99), (bad, .999)]
            self.assert_unsafe(icon, number)

    def test_split_year_must_be_in_position_and_reconfirmed(self):
        self.year_row()
        first = OcrLine("2026", 258, 134, 304, 155)
        rest = OcrLine(self.name[5:], 313, 134, 596, 155)
        self.assertEqual(self.check(first, rest), self.hit)
        self.assertEqual(self.recognize.call_count, 2)
        self.recognize.reset_mock()
        for other in (OcrLine("2025", 258, 134, 304, 155),
                      OcrLine("2027", 258, 134, 304, 155),
                      OcrLine("2026", 313, 134, 358, 155),
                      OcrLine("2027", 580, 134, 605, 155),
                      OcrLine("2", 598, 134, 612, 155),
                      OcrLine(self.name + "2", 258, 134, 609, 155)):
            self.assert_unsafe(first, rest, other)
        self.recognize.assert_not_called()
        self.recognize.side_effect = [(self.name, .99), (self.name.replace("2026", "2025"), .99)]
        self.assert_unsafe(first, rest)

    def test_digit_in_icon_needs_separate_exact_windows_read_and_two_local_reads(self):
        self.year_row()
        for y in range(122, 165):
            self.draw.line((201, y, 221, y), fill=(y, 70, 120))
        numeric = OcrLine("2" + self.name, 235, 134, 596, 155)
        with patch.object(self.screen, "_ocr_region") as win:
            for wrong in ([], [numeric], [self.hit, numeric],
                          [OcrLine(self.name.replace("2027", "2028"), 258, 134, 596, 155)],
                          [OcrLine(self.name, 267, 134, 596, 155)]):
                win.return_value = wrong
                self.assert_unsafe(numeric)
            self.recognize.assert_not_called()
            win.return_value = [self.hit]
            self.assertEqual(self.check(numeric), self.hit)
            self.assertEqual(self.recognize.call_count, 2)
            self.recognize.return_value = (self.name, .95)
            self.assert_unsafe(numeric)
            self.recognize.return_value = (self.name, .99)
            self.draw.rectangle((246, 134, 257, 154), fill="#07c160")
            self.assert_unsafe(numeric)

    def test_split_year_with_ellipsis_requires_identical_visible_name(self):
        self.year_row()
        visible = self.name[:15] + "…"
        self.hit = OcrLine(visible, 258, 134, 596, 155)
        part = OcrLine("2026", 258, 134, 304, 155)
        self.recognize.return_value = (visible, .99)
        self.assertEqual(self.check(part), self.hit)
        for wrong in (self.name, visible[:-1], self.name[:14] + "…", visible.replace("2027", "2029")):
            self.recognize.return_value = (wrong, .99)
            self.assert_unsafe(part)

    def test_query_text_and_history_are_not_extra_result_rows(self):
        query = OcrLine(self.name, 221, 20, 368, 41)
        history = OcrLine("聊天记录", 192, 181, 275, 201)
        other = OcrLine(self.name, 258, 231, 405, 252)
        self.assertEqual(self.check(query, self.avatar, history, other), self.hit)
        self.assertEqual(self.recognize.call_count, 2)

    def test_second_matching_row_cannot_be_overridden(self):
        second = OcrLine(self.name, 258, 185, 405, 206)
        self.assert_unsafe(self.avatar, second)
        self.assert_unsafe(self.noisy_end, second)
        self.recognize.assert_not_called()

    def test_ambiguous_decimal_needs_two_exact_reads_not_a_different_digit(self):
        self.name = "演示测试4.0讨论群"
        self.hit = OcrLine(self.name, 258, 134, 405, 155)
        self.recognize.return_value = (self.name, .99)
        self.assertEqual(self.check(OcrLine("演示测试4©O讨论群", 258, 134, 405, 155)), self.hit)
        self.recognize.assert_called()
        self.recognize.reset_mock()
        self.assert_unsafe(OcrLine("演示测试4.1讨论群", 258, 134, 405, 155))
        self.recognize.assert_not_called()

    def test_split_truncated_label_keeps_section_and_length_guards(self):
        name = "示例项目设计课程实验教学管理通知讨论群"
        visible = name[:14] + "…"
        self.screen._main = 1
        rows = [self.heading, OcrLine("图" + name[:8], 234, 134, 354, 155),
                OcrLine(name[8:14]+"。", 356, 134, 405, 155)]
        with patch("notice_app.wechat_screen.ctypes.windll.user32.GetDpiForWindow", return_value=144):
            self.recognize.return_value = (visible, .99)
            hit = self.screen._long_row(self.image, rows, name)
            self.assertEqual(hit.left, 258)
            self.assertEqual(hit.right, 405)
            for wrong in (name[:11]+"…", name[:14], "前"+visible, name[:13]+"2…"):
                self.recognize.return_value = (wrong, .99)
                self.assertIsNone(self.screen._long_row(self.image, rows, name))
            self.recognize.return_value = (visible, .99)
            for label in ("联系人", "聊天记录", "搜索网络结果"):
                barrier = OcrLine(label, 192, 88, 270, 108)
                self.assertIsNone(self.screen._long_row(self.image, rows+[barrier], name))
            self.recognize.side_effect = [(visible, .99), ("", .2), ("", .4)]
            self.assertIsNone(self.screen._long_row(self.image, rows, name))
