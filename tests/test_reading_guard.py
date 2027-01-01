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
            # V08 bridges reduce the remaining offset by a third each step.
            for _ in range(n):
                screen.bridge()
                self.assertGreaterEqual(screen._remaining_step, 1)
            self.assertEqual(screen._remaining_step, 1)
            self.assertEqual(sum(c.args[0] for c in screen._scroll.call_args_list), 1)

    def test_v08_rereads_ocr_rows_in_both_local_sections(self):
        screen = WeChatScreen()
        img = Image.new("RGB", (320, 240), "white")
        row = OcrLine("示例群聊", 80, 86, 150, 103)
        noise = OcrLine("示例群瞭", 80, 86, 150, 103)
        for label in ("最常使用", "群聊"):
            rows = [OcrLine(label, 24, 30, 84, 44), noise,
                    OcrLine("聊天记录", 56, 150, 145, 164)]
            with patch("notice_app.line_ocr.recognize", return_value=(row.text, .97)) as ocr:
                self.assertEqual(screen._line_result(img, rows, row.text), row)
                ocr.return_value = (row.text, .85)
                self.assertIsNone(screen._line_result(img, rows, row.text))
                ocr.return_value = (row.text+"2", .98)
                self.assertIsNone(screen._line_result(img, rows, row.text))
                self.assertIsNone(screen._line_result(img, rows[1:], row.text))

    def test_contacts_and_similar_captions_are_not_group_results(self):
        hit = OcrLine("示例群", 50, 67, 110, 82)
        for labels in (["我的群聊"], ["群聊", "联系人"], ["群聊", "公众号"]):
            rows = [OcrLine(label, 20, 10 + 20*i, 76, 24 + 20*i)
                    for i, label in enumerate(labels)]
            self.assertIsNone(group_result_from_ocr(rows + [hit], hit.text, require_unique=True))

    def test_frequent_supported_and_explicit_group_preferred(self):
        frequent = OcrLine("最常使用", 15, 10, 88, 22)
        first = OcrLine("示例群", 55, 40, 100, 55)
        group = OcrLine("群聊", 15, 117, 50, 130)
        second = OcrLine(first.text, 55, 155, 100, 170)
        select = lambda rows: group_result_from_ocr(rows, first.text, require_unique=True)
        self.assertEqual(select([frequent, first]), first)
        self.assertEqual(select([frequent, first, group, second]), second)
        self.assertIsNone(select([group, OcrLine("聊天记录", 15, 135, 85, 148), second]))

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

    def test_next_group_partial_count_is_rechecked_on_same_image_then_cached(self):
        screen = WeChatScreen()
        screen._client_geometry = lambda: (719, 314, 2561, 1529)
        screen._prepare = screen._restore_read_width = screen._check_foreground = Mock()
        screen._calibrate_layout_from_header = Mock(return_value=True)
        screen._screen = Mock(side_effect=["first", "second"])
        screen._open_checked_group = lambda name: self.assertTrue(screen._wait_for_header(name, timeout=0))
        def read(frame, box, *, scale):
            if frame == "first":
                text = "示例一群(23)"
            elif frame == "changed":
                text = "示例 25 通知群(42)"
            elif scale == 1.25:
                text = "示例 25 通知群(41)"
            else:
                text = "示例 25 通知群(4"
            return [OcrLine(text, 1192, 385, 1398, 408)]
        screen._ocr_region = Mock(side_effect=read)
        screen.open_group("示例一群")
        name = "示例 25 通知群"
        screen.open_group(name)
        self.assertEqual(screen._screen.call_count, 2)
        self.assertEqual([c.kwargs["scale"] for c in screen._ocr_region.call_args_list],
                         [2.0, 2.0, 1.0, 1.25])
        self.assertTrue(screen._verified_page_header("next", name))
        self.assertEqual(screen._ocr_region.call_count, 5)
        self.assertFalse(screen._verified_page_header("changed", name))

    def test_reprobe_cannot_approve_extra_characters_or_invalid_counts(self):
        screen = WeChatScreen()
        screen._client_geometry = lambda: (0, 0, 1280, 720)
        first = OcrLine("示例群(2", 230, 36, 320, 56)
        for text in ("示例群(2", "示例群(0)", "示例群(2O)", "示例群2(29)", "大示例群(29)"):
            with self.subTest(text=text):
                screen._ocr_region = Mock(side_effect=[[first]] +
                    [[OcrLine(text, 230, 36, 320, 56)]] * 3)
                self.assertFalse(screen._verified_page_header("frame", "示例群"))
                self.assertIsNone(screen._session_title)
        screen._ocr_region = Mock(return_value=[
            OcrLine("示例群(29)", 230, 36, 320, 56), OcrLine("2", 322, 36, 330, 56)])
        self.assertFalse(screen._verified_page_header("frame", "示例群"))
        screen._ocr_region.assert_called_once()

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

    def test_v08_frequent_does_not_cross_contacts_or_choose_two_rows(self):
        heading = OcrLine("最常使用", 20, 20, 95, 34)
        row = OcrLine("示例群", 72, 62, 134, 77)
        def select(rows):
            return group_result_from_ocr([heading, *rows], row.text, require_unique=True)
        self.assertIsNone(select([OcrLine("联系人", 20, 42, 65, 56), row]))
        with self.assertRaises(VisualError):
            select([row, OcrLine(row.text, 72, 87, 134, 102)])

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
