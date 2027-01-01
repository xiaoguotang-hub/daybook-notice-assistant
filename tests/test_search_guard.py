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

    def test_main_focus_allows_only_owned_result_overlay(self):
        self.s._inline_search = True
        self.s._query_hwnd = None
        with patch.object(w.win32gui, "GetForegroundWindow", return_value=20) as fg, \
             patch.object(w.win32gui, "WindowFromPoint", return_value=21), \
             patch.object(w.win32gui, "GetAncestor", return_value=21), \
             patch.object(self.s, "_owned_search", return_value=True) as owned:
            self.assertEqual(self.s._result_window((96, 98)), 21)
            fg.return_value = 99
            with self.assertRaises(w.Interrupted):
                self.s._result_window((96, 98))
            fg.return_value = 20
            owned.return_value = False
            with self.assertRaises(w.Interrupted):
                self.s._result_window((96, 98))

    def test_popup_avatar_and_web_boundary_need_full_name(self):
        screen = self.s
        image = Image.new("RGB", (570, 360), "white")
        image.paste((0, 170, 80), (120, 98, 395, 119))
        image.paste("black", (54, 78, 107, 135))
        name = "示例班级群消息提醒及会议通知一组"
        rows = [w.OcrLine("最常使用",54,28,125,46),
                w.OcrLine("头像",54,80,106,99),
                w.OcrLine("搜索网络结果",90,170,225,189)]
        match = w.OcrLine(name,120,98,395,119)
        screen._popup_rows = lambda rs: (rs, (0,0,552,290))
        check = lambda: screen._highlighted_result(image, rows, name)
        with patch("notice_app.line_ocr.recognize",return_value=(name,.99)) as rec:
            self.assertIsNone(check())
            rows.append(match)
            self.assertEqual(check().center, match.center)
            rec.return_value = (name[:-2] + "...", .999)
            self.assertIsNone(check())
            self.assertTrue(screen._truncated_result)
            rec.return_value = (name, .99)
            rows.append(w.OcrLine(name,120,136,395,156))
            self.assertIsNone(check())
            rows.pop()
            image.paste("black", (111,98,119,119))
            self.assertIsNone(check())

    def test_owned_popup_ignores_separated_icon_shadow_and_avatar_only(self):
        s = self.s
        img = Image.new("RGB", (800, 450), "white")
        name = "通知群聊"
        img.paste((0, 170, 80), (120, 98, 190, 118))
        img.paste("black", (54, 82, 109, 129))
        img.paste("grey", (470, 98, 490, 118))
        s._popup_rows = lambda rows: (rows, (0, 0, 552, 291))
        rows = [w.OcrLine("最常使用", 54, 28, 124, 45),
                w.OcrLine("图", 54, 84, 106, 99),
                w.OcrLine(name, 120, 97, 190, 118),
                w.OcrLine("图标", 469, 97, 490, 118),
                w.OcrLine("框外", 469, 95, 597, 118),
                w.OcrLine("背景", 515, 140, 582, 160),
                w.OcrLine("搜索网络结果", 92, 171, 200, 190)]
        with patch("notice_app.line_ocr.recognize",return_value=(name,.999)):
            self.assertEqual(s._highlighted_result(img, rows, name).text, name)
            for other in (w.OcrLine("2", 192, 98, 202, 118),
                          w.OcrLine("同名", 121, 129, 223, 149)):
                self.assertIsNone(s._highlighted_result(img, rows+[other], name))
            img.paste("black", (448, 100, 479, 117))
            self.assertIsNone(s._highlighted_result(img, rows, name))
        self.assertEqual(w._popup_label_rows(img, rows, None), rows)

    def test_clipped_label_requires_verified_geometry_and_visible_tail(self):
        name = "教学工作通知办公室实验报告预约提醒第一组"
        prefix = name[:-2]
        bounds = (0, 0, 552, 290)
        img = Image.new("RGB", (560, 360), "white")
        for x in range(60, 100):
            img.paste((x, 50, 120), (x, 87, x+1, 130))
        img.paste((0, 170, 80), (120, 98, 430, 119))
        top = w.OcrLine("最常使用", 54, 28, 125, 46)
        group = w.OcrLine("群聊", 54, 28, 94, 46)
        end = w.OcrLine("聊天记录", 54, 170, 125, 189)
        with patch("notice_app.line_ocr.recognize", return_value=(prefix+"…", .99)) as rec:
            check = lambda: w._clipped_label(img, [top, end], bounds, name)
            hit = check()
            self.assertEqual(hit.row.text, prefix)
            behind = w.OcrLine("背景", 515, 140, 582, 160)
            self.assertEqual(w._clipped_label(img, [top, behind, end], bounds, name), hit)
            self.assertIsNone(w._clipped_label(img, [top, end], None, name))
            self.assertIsNone(w._clipped_label(img, [top, group, end], bounds, name))
            self.assertIsNone(w._clipped_label(img, [top], bounds, name))
            self.assertIsNone(w._clipped_label(img, [top, w.OcrLine("另一行", 121, 129, 240, 148), end], bounds, name))
            for text, confidence in [(prefix, .99), (prefix+"...", .94), ("错"+prefix+"...", 1)]:
                rec.return_value = (text, confidence)
                self.assertIsNone(check())
            rec.return_value = (prefix+"...", .99)
            tail_check = lambda: w._clipped_label(img, [group, end], bounds, name, suffix=True)
            self.assertIsNone(tail_check())  # stale full-name search
            img.paste("black", (120, 98, 211, 119))
            self.assertIsNone(w._clipped_label(img, [top, end], bounds, name, suffix=True))
            self.assertIsNone(tail_check())  # green part does not match
            rec.side_effect = [(prefix+"...", .99), (prefix[7:]+"..", .98)]
            self.assertEqual(tail_check(), hit)
            # WeChat promotes previously opened groups even for a suffix query.
            frequent = lambda: w._clipped_label(img, [top, end], bounds, name, suffix=True, reference=hit)
            rec.side_effect = [(prefix+"...", .99), (prefix[7:]+"..", .98)] * 2
            self.assertEqual(frequent(), hit)
            img.paste((0, 10, 20), (60, 87, 73, 130))
            self.assertIsNone(frequent())

    def test_clipped_result_rejects_changed_avatar_and_moving_rows(self):
        s = self.s
        s._sleep = Mock()
        s._popup_rows = lambda rows: (rows, (0, 0, 300, 200))
        s._result_window = Mock(return_value=20)
        s._multi_result = Mock(return_value=(None, [w.OcrLine("聊天记录", 40, 172, 128, 191)]))
        old = w._ClippedHit(w.OcrLine("visible", 120, 98, 430, 118), b"one")
        other = w._ClippedHit(old.row, b"two")
        moved = w._ClippedHit(w.OcrLine("visible", 120, 116, 430, 136), b"one")
        for pair in [[other], [old, moved], [old, None]]:
            with patch.object(w, "_clipped_label", side_effect=pair):
                with self.assertRaises(w.VisualError) as err:
                    s._read_clipped_pair("name", old)
                self.assertEqual(err.exception.code, "visual_group_not_found")

    def test_late_popup_boundary_does_not_count_towards_two_frames(self):
        s = self.s
        s._sleep = Mock()
        s._popup_rows = lambda rows: (rows, (0, 0, 552, 291))
        s._result_window = Mock(return_value=20)
        end = w.OcrLine("搜索网络结果", 92, 171, 201, 190)
        first = w.OcrLine("最常使用", 54, 28, 124, 46)
        s._multi_result = Mock(side_effect=[(None,[first]), (None,[first,end]), (None,[first,end])])
        old = w._ClippedHit(w.OcrLine("visible",120,98,430,118), b"one")
        with patch.object(w, "_clipped_label", return_value=old) as recognize:
            self.assertEqual(s._read_clipped_pair("name", old), (old,20))
        self.assertEqual(recognize.call_count, 2)
        self.assertEqual(s._screen.call_count, 3)

    def test_frequent_repaint_gets_fresh_multiscale_pass(self):
        s = self.s
        s._sleep = Mock()
        row = w._FrequentHit("目标群名", 120, 98, 207, 120)
        s._multi_result = Mock(return_value=(None, []))
        s._highlighted_result = Mock(side_effect=[None, row])
        old = s._screen.return_value
        new = old.copy()
        new.putpixel((121, 170), (255,255,255))
        s._box = Mock(return_value=(0,0,400,300))
        s._screen.side_effect = [old, new]
        with patch.object(w.time, "monotonic", side_effect=[0, .6, .7, .95, 1.0]):
            self.assertEqual(s._wait_for_group_result(row.text), row)
        self.assertEqual(s._multi_result.call_count, 2)

    def test_clipped_result_needs_two_complete_titles_before_reading(self):
        name = "教学工作通知办公室实验报告预约提醒第一组"
        s = self.s
        for method in ("_prepare", "_restore_read_width", "_sleep", "_ctrl_combo",
                       "_tap", "_type_text", "_click_line", "_settle_result_click", "dump_header_debug"):
            setattr(s, method, Mock())
        s._wait_for_search_popup = Mock(return_value=True)
        s._truncated_result = True
        s._wait_for_group_result = Mock(return_value=None)
        row = w.OcrLine(name[:-2], 100, 100, 240, 123)
        s._read_clipped_pair = Mock(return_value=(w._ClippedHit(row, b"avatar"), 20))
        s._result_window = Mock(return_value=20)
        s._wait_for_header = Mock(return_value=True)
        s._verified_page_header = Mock(return_value=False)
        with self.assertRaises(w.VisualError) as err:
            s._open_checked_group(name)
        self.assertEqual(err.exception.code, "visual_title_mismatch")
        self.assertEqual([args[0] for args, _ in s._type_text.call_args_list], [name, name[7:]])
        s._click_line.assert_called_once_with(row)
        s._wait_for_header.assert_called_once_with(name, timeout=10.0)
        s._verified_page_header.assert_called_once_with(s._screen.return_value, name)
        self.assertTrue(s._aborted)

    def test_switch_during_ocr(self):
        with patch.object(w.win32gui, "GetForegroundWindow", side_effect=[21,21,20]):
            with self.assertRaises(w.Interrupted):
                self.s._wait_for_search_popup()
        self.assertTrue(self.s._aborted)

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
