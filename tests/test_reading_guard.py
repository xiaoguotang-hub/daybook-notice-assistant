import unittest
from unittest.mock import Mock, patch
from PIL import Image
from notice_app.visual import VisualError
from notice_app.wechat_screen import WeChatScreen, OcrLine, group_result_from_ocr


class ReadingGuard(unittest.TestCase):
    def test_full_name_only(self):
        name = "计算机学院2025级1班"
        for text in [name, name.replace("1班", "2班"), name.replace("1班", "11班"),
                     name[:-2], name + "A", name + "(2)", name + "！"]:
            rows = [OcrLine("群聊", 20, 20, 47, 34), OcrLine(text, 55, 55, 214, 70)]
            hit = group_result_from_ocr(rows, name, require_unique=True)
            self.assertEqual(bool(hit), text == name, text)

    def test_bridge_converges_without_crossing_verified_page(self):
        for n in range(1, 17):
            screen = WeChatScreen()
            screen._scroll = Mock()
            screen._check_foreground = Mock()
            screen._step = n
            screen.older()
            screen.bridge()
            screen.bridge()
            self.assertEqual(screen._remaining_step, 1)
            self.assertEqual(sum(c.args[0] for c in screen._scroll.call_args_list), 1)

    def test_missing_row_requires_group_section_and_stable_reread(self):
        screen = WeChatScreen()
        img = Image.new("RGB", (320, 240), "white")
        img.paste((0, 170, 80), (80, 86, 150, 103))
        rows = [OcrLine("群聊", 24, 30, 54, 44), OcrLine("搜索网络结果", 56, 150, 145, 164)]
        screen._sleep = screen._check_foreground = Mock()
        screen._screen = Mock(return_value=img)
        screen._box = Mock(return_value=(0, 0, 320, 240))
        screen._search_lines = Mock(return_value=rows)
        screen._multi_result = Mock(return_value=(None, rows))
        with patch("notice_app.line_ocr.recognize", return_value=("示例群聊", .97)) as ocr:
            first = screen._wait_for_group_result("示例群聊", 0)
            self.assertEqual(screen._confirm_group_result(first, "示例群聊").top, 86)
            self.assertEqual(ocr.call_count, 2)
            frequent = [OcrLine("最常使用", 24, 30, 84, 44), rows[1]]
            self.assertIsNone(screen._highlighted_result(img, frequent, "示例群聊"))
            ocr.side_effect = [("示例群聊", .97), ("示例群聊2", .98)]
            with self.assertRaises(VisualError):
                first = screen._wait_for_group_result("示例群聊", 0)
                screen._confirm_group_result(first, "示例群聊")
            img.paste("black", (151, 87, 156, 102))
            self.assertIsNone(screen._highlighted_result(img, rows, "示例群聊"))

    def test_issue12_frequent_missing_green_row_two_frames(self):
        # C-local fixture from #12, with no Windows OCR box for the label.
        screen = WeChatScreen()
        image = Image.new("RGB", (320, 240), "white")
        image.paste((0, 170, 80), (80, 86, 150, 103))
        rows = [OcrLine("最常使用", 24, 30, 84, 44),
                OcrLine("聊天记录", 24, 150, 84, 164),
                OcrLine("搜索网络结果", 56, 210, 145, 224)]
        screen._sleep = screen._check_foreground = Mock()
        screen._screen = Mock(return_value=image)
        screen._box = Mock(return_value=(0, 0, 320, 240))
        screen._search_lines = Mock(return_value=rows)
        screen._scaled_result_lines = Mock(return_value=rows)
        with patch("notice_app.line_ocr.recognize", return_value=("示例群聊", .965489)) as rec:
            first = screen._wait_for_group_result("示例群聊", 0)
            self.assertEqual(first.center, (115, 94))
            self.assertEqual(screen._confirm_group_result(first, "示例群聊"), first)
            self.assertEqual(rec.call_count, 2)
            self.assertEqual(rec.call_args.args[1], (77, 83, 153, 106))
            rec.return_value = ("示例群聊2", .99)
            with self.assertRaises(VisualError):
                screen._confirm_group_result(first, "示例群聊")
            rec.return_value = ("示例群聊", .94)
            self.assertIsNone(screen._highlighted_result(image, rows, "示例群聊"))
            rec.return_value = ("示例群聊", .99)
            for label in ("联系人(2)", "公众号", "小程序", "示例群聊", "2", "群聊"):
                with self.subTest(label=label):
                    other = OcrLine(label, 90, 112, 163, 127)
                    self.assertIsNone(screen._highlighted_result(image, rows + [other], "示例群聊"))
            image.paste("black", (151, 87, 156, 102))
            self.assertIsNone(screen._highlighted_result(image, rows, "示例群聊"))
            image.paste((0, 170, 80), (80, 111, 150, 128))
            self.assertIsNone(screen._highlighted_result(image, rows, "示例群聊"))

    def test_issue12_symbols_before_member_count(self):
        for name in ("【班群】", "C++", "A(2)", "🐱群", "【示例学生会通知交流群2026】"):
            heading = OcrLine("群聊", 20, 20, 50, 34)
            row = OcrLine(name+"（32）", 72, 62, 178, 77)
            self.assertIs(group_result_from_ocr([heading, row], name), row)
            self.assertIsNone(group_result_from_ocr([heading, row], name, require_unique=True))

    def test_contacts_and_similar_captions_are_not_group_results(self):
        hit = OcrLine("示例群", 50, 67, 110, 82)
        for labels in (["我的群聊"], ["群聊", "联系人"], ["群聊", "公众号"]):
            rows = [OcrLine(label, 20, 10 + 20*i, 76, 24 + 20*i)
                    for i, label in enumerate(labels)]
            self.assertIsNone(group_result_from_ocr(rows + [hit], hit.text, require_unique=True))

    def test_only_explicit_group_section_allows_click(self):
        frequent = OcrLine("最常使用", 15, 10, 88, 22)
        first = OcrLine("示例群", 55, 40, 100, 55)
        group = OcrLine("群聊", 15, 117, 50, 130)
        second = OcrLine(first.text, 55, 155, 100, 170)
        select = lambda rows: group_result_from_ocr(rows, first.text, require_unique=True)
        self.assertIsNone(select([frequent, first]))
        self.assertEqual(select([frequent, first, group, second]), second)
        self.assertIsNone(select([group, OcrLine("聊天记录", 15, 135, 85, 148), second]))

    def test_distant_group_can_block_but_not_authorize_a_click(self):
        heading = OcrLine("群聊", 95, 20, 127, 36)
        first = OcrLine("示例群", 147, 51, 195, 67)
        distant = OcrLine(first.text, 147, 175, 195, 191)
        history = OcrLine("聊天记录", 95, 206, 159, 222)
        rows = [heading, distant, history]
        self.assertIsNone(group_result_from_ocr(rows, first.text, require_unique=True))
        with self.assertRaises(VisualError) as error:
            group_result_from_ocr([first, *rows], first.text, require_unique=True)
        self.assertEqual(error.exception.code, "visual_group_not_found")

    def test_same_name_in_another_section_does_not_block_a_group(self):
        heading = OcrLine("群聊", 95, 20, 127, 36)
        first = OcrLine("示例群", 147, 51, 195, 67)
        other = OcrLine(first.text, 147, 175, 195, 191)
        for label in ("联系人", "聊天记录(2)", "搜索网络结果", "最常使用"):
            with self.subTest(label=label):
                rows = [heading, first, OcrLine(label, 95, 140, 191, 156), other]
                self.assertEqual(group_result_from_ocr(rows, first.text, require_unique=True), first)

    def test_manual_never_searches_even_when_second_frame_changes(self):
        for title in ("示例群(29)", "示例群(37)", "示例群2(29)", "示例群", "示例群(0)", "示例群(2男)"):
            with self.subTest(title=title):
                screen = WeChatScreen()
                screen.current_only = True
                screen._prepare = screen._restore_read_width = screen._check_foreground = Mock()
                screen._ctrl_combo = screen._click_line = screen._type_text = Mock()
                screen._screen = Mock(side_effect=["示例群(29)", title])
                screen._panel_lines = Mock(return_value=[])
                screen._sleep = Mock()
                screen._calibrate_layout_from_header = Mock(return_value=True)
                def header(image, name):
                    screen._last_header_ocr_lines = [OcrLine(image, 190, 30, 300, 48)]
                    return True
                screen._header_matches = header
                if title == "示例群(29)":
                    screen.open_group("示例群")
                    screen._calibrate_layout_from_header.assert_called_once()
                else:
                    with self.assertRaises(VisualError):
                        screen.open_group("示例群")
                    screen._calibrate_layout_from_header.assert_not_called()
                screen._ctrl_combo.assert_not_called()

    def test_header_fragments_need_one_baseline(self):
        screen = WeChatScreen()
        screen._header_matches = Mock(return_value=True)
        for top in [10, 50]:
            screen._last_header_ocr_lines = [OcrLine("示例群", 210, 10, 265, 28),
                                             OcrLine("(29)", 268, top, 300, top+18)]
            self.assertEqual(screen._verified_page_header(None, "示例群"), top == 10)

    def test_same_row_extra_text_and_cross_scale_disagreement(self):
        screen = WeChatScreen()
        screen._check_foreground = Mock()
        frame = Image.new("RGB", (500, 250), "white")
        title = OcrLine("群聊", 20, 20, 50, 34)
        hit = OcrLine("示例群", 72, 62, 125, 77)
        for extra in (OcrLine("2", 126, 62, 136, 77), OcrLine("A", 61, 62, 71, 77),
                      OcrLine("示例群2", 72, 62, 136, 77), OcrLine("示例群", 72, 86, 136, 101)):
            with self.subTest(extra=extra.text):
                screen._scaled_result_lines = Mock(side_effect=[[title, hit], [extra]])
                with self.assertRaises(VisualError):
                    screen._multi_result(frame, hit.text)
        screen._scaled_result_lines = Mock(side_effect=[[title, hit], [OcrLine("联系人", 20, 42, 65, 56)]])
        self.assertIsNone(screen._multi_result(frame, hit.text)[0])

    def test_search_is_bounded_horizontally_and_vertically(self):
        title = OcrLine("群聊", 20, 100, 50, 114)
        row = OcrLine("目标群", 72, 145, 125, 160)
        def find(rows):
            return group_result_from_ocr(rows, row.text, require_unique=True)
        self.assertIsNone(find([title, OcrLine(row.text, 820, 145, 900, 160)]))
        before = [OcrLine("最常使用", 20, 5, 95, 19), OcrLine("联系人", 20, 62, 71, 76)]
        self.assertEqual(find(before+[title, row]), row)
        for end in ("聊天记录(2)", "搜索网络果", "搜索网络结果"):
            self.assertIsNone(find(before+[OcrLine(end, 20, 80, 100, 94), title, row]))

    def test_symbols_and_33_similar_names_do_not_authorize_a_click(self):
        title = OcrLine("群聊", 20, 20, 50, 34)
        for name in ("【班群】", "C++", "A(2)", "🐱群", "数学1班", "学生会通知群2026",
                     "2026级一班", "班委群2", "组织部-1", "课程A", "物理实验"):
            row = OcrLine(name, 72, 62, 178, 77)
            self.assertEqual(group_result_from_ocr([title, row], name, require_unique=True), row)
            self.assertTrue(WeChatScreen._same_short_result(row, row, name))
            for wrong in (name+"2", "A"+name, name+"(3)"):
                other = OcrLine(wrong, 72, 62, 190, 77)
                self.assertIsNone(group_result_from_ocr([title, other], name, require_unique=True))
                self.assertFalse(WeChatScreen._same_short_result(row, other, name))

    def test_highlight_edge_recovery_and_black_prefix(self):
        screen = WeChatScreen()
        rows = [OcrLine("群聊", 20, 20, 50, 34), OcrLine("聊天记录(1)", 20, 136, 112, 150)]
        image = Image.new("RGB", (340, 220), "white")
        image.paste((0, 175, 80), (68, 56, 127, 72))
        with patch("notice_app.line_ocr.recognize", return_value=("目标群", .97)):
            self.assertEqual(screen._highlighted_result(image, rows, "目标群").left, 68)
            image.paste("black", (58, 56, 67, 72))
            self.assertIsNone(screen._highlighted_result(image, rows, "目标群"))

    def test_header_ignores_distant_controls_not_adjacent_prefix(self):
        screen = WeChatScreen()
        screen._header_matches = Mock(return_value=True)
        hit = OcrLine("示例群(29)", 210, 26, 310, 44)
        screen._last_header_ocr_lines = [OcrLine("搜索", 90, 26, 130, 44), hit]
        self.assertTrue(screen._verified_page_header(None, "示例群"))
        screen._last_header_ocr_lines = [OcrLine("大", 190, 26, 208, 44), hit]
        self.assertFalse(screen._verified_page_header(None, "示例群"))
        screen._last_header_ocr_lines = [OcrLine("示例群(17)", 210, 26, 310, 44)]
        self.assertFalse(screen._verified_page_header(None, "示例群"))

    def test_failed_search_does_not_dump_by_default(self):
        screen = WeChatScreen()
        screen._last_search_image = Mock()
        with patch.dict("os.environ", {"NOTICE_OCR_DEBUG": ""}):
            self.assertIsNone(screen.dump_search_debug())
        screen._last_search_image.save.assert_not_called()

    def test_manual_refuses_search_overlay(self):
        screen = WeChatScreen()
        screen._screen = screen._check_foreground = Mock()
        screen._panel_lines = Mock(return_value=[OcrLine("最近在搜", 100, 40, 166, 54)])
        screen._header_matches = Mock()
        with self.assertRaisesRegex(VisualError, "关闭微信搜索框"):
            screen._open_current("示例群")
        screen._header_matches.assert_not_called()

    def test_winrt_word_boxes_back_to_screen(self):
        from types import SimpleNamespace
        from notice_app.wechat_screen import _ocr_box
        # Synthetic 125% panel, OCR chose -4.3 degrees on the enlarged crop.
        word = SimpleNamespace(x=560, y=379, width=248, height=63)
        self.assertEqual(_ocr_box([word], (2282, 1339), None), (560, 379, 808, 442))
        l, t, r, b = _ocr_box([word], (2282, 1339), -4.3)
        self.assertAlmostEqual((l+r)/5.5, 242, delta=3)
        self.assertAlmostEqual(38+(t+b)/5.5, 201, delta=3)
        for angle in (-90, 90):
            center = SimpleNamespace(x=45, y=35, width=10, height=10)
            self.assertEqual(_ocr_box([center], (100, 80), angle), (45, 35, 55, 45))

    def test_overlapping_numeric_disagreement_is_ambiguous(self):
        heading = OcrLine("群聊", 20, 20, 50, 34)
        hit = OcrLine("学院1班", 72, 62, 139, 77)
        for other in ("学院11班", "学院2班"):
            rows = [heading, hit, OcrLine(other, 72, 62, 149, 77)]
            with self.assertRaises(VisualError):
                group_result_from_ocr(rows, hit.text, require_unique=True)
