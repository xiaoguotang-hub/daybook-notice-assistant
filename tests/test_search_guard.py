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
