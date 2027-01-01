import unittest
from unittest.mock import Mock, patch
from PIL import Image
from notice_app import wechat_screen as w


class SearchGuard(unittest.TestCase):
    def setUp(self):
        s = self.s = w.WeChatScreen()
        s._main = 20
        s._search_active = True
        s._check_foreground = Mock()
        s._screen = Mock(return_value=Image.new("RGB", (400,300)))
        s._search_lines = Mock(return_value=[w.OcrLine("最近在搜",100,60,150,80)])
        s._client_geometry = lambda: (0,0,400,300)

    def test_v08_local_rows_and_visible_ellipsis_need_a_stable_second_frame(self):
        s = self.s
        name = "教学工作通知办公室实验报告预约提醒第一组"
        s._sleep = Mock()
        end = w.OcrLine("聊天记录", 24, 150, 84, 164)
        for label in ("最常使用", "群聊"):
            heading = w.OcrLine(label, 24, 30, 84, 44)
            for text in (name, name[:-2] + "…"):
                with self.subTest(label=label, text=text):
                    row = w.OcrLine(text, 80, 86, 230, 103)
                    rows = [heading, row, end]
                    s._search_lines.return_value = rows
                    s._scaled_result_lines = Mock(return_value=rows)
                    hit = s._wait_for_group_result(name, timeout=0)
                    self.assertEqual(hit, row)
                    self.assertEqual(s._confirm_group_result(hit, name), row)
                    changed = [heading, w.OcrLine(text, 80, 106, 230, 123), end]
                    s._search_lines.return_value = changed
                    s._scaled_result_lines.return_value = changed
                    with self.assertRaises(w.VisualError):
                        s._confirm_group_result(hit, name)
            for text in (name[:8] + "…", name[:-2], name + "2"):
                row = w.OcrLine(text, 80, 86, 230, 103)
                self.assertIsNone(w.group_result_from_ocr([heading, row, end], name, require_unique=True))

    def test_frequent_contact_without_member_count_stops_before_page(self):
        s = self.s
        for method in ("_prepare", "_restore_read_width", "_sleep", "_ctrl_combo",
                       "_tap", "_type_text", "_click_line", "_settle_result_click",
                       "dump_header_debug", "page"):
            setattr(s, method, Mock())
        name = "示例通知群"
        hit = w.OcrLine(name, 120, 98, 180, 112)
        rows = [w.OcrLine("最常使用", 100, 60, 144, 77), hit]
        s._wait_for_search_popup = Mock(return_value=True)
        s._search_lines.return_value = rows
        s._scaled_result_lines = Mock(return_value=rows)
        s._wait_for_header = Mock(return_value=False)
        with patch.object(w.win32gui, "WindowFromPoint", return_value=s._main), \
             patch.object(w.win32gui, "GetAncestor", return_value=s._main):
            with self.assertRaises(w.VisualError) as err:
                s.open_group(name)
        self.assertEqual(err.exception.code, "visual_title_mismatch")
        s.page.assert_not_called()
        self.assertTrue(s._aborted)

    def test_result_may_use_only_a_verified_wechat_popup_with_main_focus(self):
        s = self.s
        s._search_active = False
        with patch.object(w.win32gui, "GetForegroundWindow", return_value=s._main) as focus, \
             patch.object(s, "_owned_search", return_value=True) as owned:
            self.assertTrue(s._result_owner_matches(21))
            owned.assert_called_once_with(21, result=True)
            focus.return_value = 99
            self.assertFalse(s._result_owner_matches(21))
            s._query_hwnd = 22
            self.assertFalse(s._result_owner_matches(21))

    def test_verified_group_must_still_belong_to_the_search_window(self):
        s = self.s
        for method in ("_prepare", "_restore_read_width", "_sleep", "_ctrl_combo",
                       "_tap", "_type_text", "_click_line", "_settle_result_click"):
            setattr(s, method, Mock())
        name = "示例通知群"
        hit = w.OcrLine(name, 120, 98, 180, 112)
        rows = [w.OcrLine("群聊", 100, 60, 144, 77), hit]
        s._wait_for_search_popup = Mock(return_value=True)
        s._search_lines.return_value = rows
        s._multi_result = Mock(return_value=(hit, rows))
        s._wait_for_header = Mock(return_value=True)
        with patch.object(w.win32gui, "WindowFromPoint", return_value=21), \
             patch.object(w.win32gui, "GetAncestor", return_value=21) as root:
            with self.assertRaises(w.Interrupted):
                s._open_checked_group(name)
            s._click_line.assert_not_called()
            root.return_value = s._main
            s._open_checked_group(name)
            s._click_line.assert_called_once_with(hit)
            self.assertEqual(s._screen.call_count, 4)
            s._wait_for_header.assert_called_once_with(name, timeout=10.0)

    def test_switch_during_ocr(self):
        with patch.object(w.win32gui, "GetForegroundWindow", side_effect=[21,21,20]):
            with self.assertRaises(w.Interrupted):
                self.s._wait_for_search_popup()
        self.assertTrue(self.s._aborted)

    def test_weak_year_read_changes_only_query_and_verifies_again(self):
        s = self.s
        name = "2026-2027学年示例课程项目通知群"
        for method in ("_prepare", "_restore_read_width", "_sleep", "_ctrl_combo",
                       "_tap", "_type_text", "_click_line", "_settle_result_click"):
            setattr(s, method, Mock())
        row = w.OcrLine(name, 100, 98, 320, 112)
        caption = w.OcrLine("群聊", 60, 50, 92, 67)
        part = w.OcrLine("2026", 100, 98, 132, 112)
        s._wait_for_search_popup = Mock(return_value=True)
        s._wait_for_header = Mock(return_value=True)
        s._multi_result = Mock(return_value=(row, [caption, row]))
        s._result_owner_matches = Mock(return_value=True)
        s._search_lines.side_effect = [[caption, row, part], [caption, row], [caption, row]]
        with patch("notice_app.line_ocr.recognize", return_value=(name, .91)), \
             patch.object(w.win32gui, "WindowFromPoint", return_value=s._main), \
             patch.object(w.win32gui, "GetAncestor", return_value=s._main):
            s.open_group(name)
        self.assertEqual([c.args[0] for c in s._type_text.call_args_list], [name, name[-6:]])
        self.assertEqual(s._wait_for_search_popup.call_count, 2)
        s._click_line.assert_called_once_with(row)
        s._wait_for_header.assert_called_once_with(name, timeout=10.)

        s._click_line.reset_mock()
        s._type_text.reset_mock()
        other = w.OcrLine(name.replace("2026", "2025"), 100, 98, 320, 112)
        s._search_lines.side_effect = [[caption, row, other]]
        with self.assertRaises(w.VisualError) as err:
            s.open_group(name)
        self.assertEqual(err.exception.search_reason, "ambiguous_suffix")
        s._type_text.assert_called_once_with(name)
        s._click_line.assert_not_called()

    def test_switch_during_capture(self):
        with patch.object(w.win32gui, "GetForegroundWindow", side_effect=[21,20]):
            self.assertFalse(self.s._wait_for_search_popup(0))
        self.s._search_lines.assert_not_called()

    def test_pin_popup(self):
        with patch.object(w.win32gui, "GetForegroundWindow", return_value=21), patch.object(self.s,"_owned_search",return_value=True):
            self.assertTrue(self.s._wait_for_search_popup())
            self.assertEqual(self.s._query_hwnd,21)

    def test_pin_main(self):
        with patch.object(w.win32gui, "GetForegroundWindow", return_value=20):
            self.assertTrue(self.s._wait_for_search_popup())
            self.assertFalse(self.s._search_active)

    def test_unchanged_then_result(self):
        s=self.s
        name="示例通知群"
        row=w.OcrLine(name,120,98,180,112)
        s._search_lines.side_effect=[[],[w.OcrLine("群聊",100,60,144,77),row]]
        old=s._screen.return_value
        new=old.copy()
        new.putpixel((121,100),(255,255,255))
        s._screen.side_effect=[old,old,new]
        s._sleep=Mock()
        self.assertEqual(s._wait_for_group_result(name),row)
        self.assertEqual(s._search_lines.call_count,2)
        self.assertEqual(s._check_foreground.call_count,3)

    def test_clock_disagreement(self):
        for vote,confidence,expected in [("昨天 06:25",.99,"昨天 06:25"),
                                         ("昨天 05:25",.99,"昨天 05:25"),
                                         ("昨天 07:25",.99,"bad"),
                                         ("昨天 06:25",.80,"bad")]:
            def marker(text):
                return w.OcrLine(text,420,50,480,62)
            self.s._ocr_region=Mock(side_effect=[[marker("昨天 05:25")],[marker("昨天 06:25")]])
            with patch("notice_app.line_ocr.recognize",return_value=(vote,confidence)):
                out=self.s._time_rows(Image.new("RGB",(900,300)),(0,0,900,300),[marker("bad")])
                self.assertEqual(out,[marker(expected)])

    def test_tail_recovery(self):
        im=Image.new("RGB",(400,200),(238,)*3)
        im.paste((20,)*3,(60,88,92,101))
        rows=[w.OcrLine("first",60,50,300,63),w.OcrLine("second",60,69,299,82)]
        tail=w.OcrLine("末尾。",60,88,92,101)
        with patch("notice_app.line_ocr.recognize",return_value=(tail.text,.99)):
            for inputs in (rows,rows+[tail]):
                self.assertEqual(self.s._wrapped_tails(im,(0,0,400,200),inputs),rows+[tail])
        with patch("notice_app.line_ocr.recognize",side_effect=[("末尾。",.99),("其他。",.99)]):
            self.assertEqual(self.s._wrapped_tails(im,(0,0,400,200),rows),rows)
