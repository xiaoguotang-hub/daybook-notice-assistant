from datetime import datetime
import unittest
from unittest.mock import patch
import numpy as np
from PIL import Image, ImageDraw
from notice_app.vision_frames import register, splice, label_band, consensus, time_bands
from notice_app.visual import read_group, VisualError, history_consensus
from notice_app.visual import ScreenText, verified_time_block, anchor_context_for, confirmed_history_boundary


class FrameTests(unittest.TestCase):
    def test_recheck_survives_page_splice_without_conflating_equal_rows(self):
        from notice_app.visual import _history_pages
        cache = {}
        def row():
            value = ScreenText("重复文本")
            value.ocr_box = (1, 2, 3, 4)
            return value
        older, overlap, newer = row(), row(), row()
        current = [overlap, newer]
        list(_history_pages(current, current, [["a","b"], ["A","B"]], cache))
        pages = _history_pages([older, newer], [older, overlap],
                               [["c","d"], ["C","D"]], cache)
        self.assertEqual(list(pages), [["c","b"], ["C","B"]])
        self.assertFalse(list(_history_pages([older], [older], [[]], cache)))


    def test_timed_tail_needs_distinct_prefix_and_unchanged_critical_tokens(self):
        now = datetime(2027, 1, 2, 12)
        prefix = "外语组汇报材料整理通知"
        anchor = [prefix, "校内资料第5期汇编", "附表甲"]
        ctx = anchor_context_for(["09:00", *anchor], anchor, now)
        view = [prefix, "09:00", "校內资料第5期汇偏", "附表甲"]
        self.assertEqual(history_consensus([view, view], anchor, ctx, now)[0], 4)
        for bad in (view[1:], view + [view[-1]], [prefix, "09:01", *view[2:]],
                    [prefix, "09:00", view[2].replace("5", "6"), view[-1]]):
            self.assertIsNone(history_consensus([bad, bad], anchor, ctx, now))

    def test_wrapped_tail_must_end_on_unique_row_and_keep_numbers(self):
        now = datetime(2027, 1, 2, 12)
        anchor = ["院系报名信息通知", "有关实验课程考核的详细要求请于30日之前查阅"]
        ctx = anchor_context_for(["09:00", *anchor], anchor, now)
        view = ["09:00", "其他通知", anchor[1][:10], anchor[1][10:]]
        self.assertEqual(history_consensus([view, view], anchor, ctx, now)[0], 4)
        for bad in (view + view[2:], [*view[:-1], view[-1]+"附注"],
                    [*view[:-1], view[-1].replace("30","31")]):
            self.assertIsNone(history_consensus([bad, bad], anchor, ctx, now))

    def test_repeated_reply_requires_complete_sequence(self):
        now = datetime(2027, 1, 2, 12)
        anchor = ["暑期报名文件查收通知", "活动申请表格详情", "已签收", "文艺组选手申请表格", "已签收"]
        ctx = anchor_context_for(["09:00", *anchor], anchor, now)
        view = ["09:00", *anchor[:3], "文艺組选手申请表偏", anchor[-1]]
        self.assertEqual(history_consensus([view, view], anchor, ctx, now)[0], 6)
        view[2] = "无关信息"
        self.assertIsNone(history_consensus([view, view], anchor, ctx, now))

    def test_extra_crops_only_recheck_disputed_rows(self):
        from notice_app.wechat_screen import WeChatScreen
        from unittest.mock import Mock
        screen = Mock()
        rows = [ScreenText("甲组活动"), ScreenText("乙组活动")]
        for j, row in enumerate(rows):
            row.ocr_box = (30, 20 + 30*j, 100, 35 + 30*j)
        calls = []
        def detect(image, box):
            calls.append(box)
            if box[1] > 30:
                return "乙组活动", .99
            return ("甲组活勤" if box[1] in (13, 11) else "甲组活动"), .99
        with patch("notice_app.line_ocr.recognize", side_effect=detect):
            views = list(WeChatScreen.history_views(screen, rows, datetime(2027,1,2)))
        self.assertEqual(views, [rows] * 3)
        self.assertEqual(len(calls), 10)
        self.assertEqual(len(set(calls)), 10)

    def test_small_pane_retry_uses_one_notch_until_height_recovers(self):
        from notice_app.wechat_screen import WeChatScreen
        from unittest.mock import Mock
        screen = Mock(_fine_scroll=True, enhanced_read=False)
        screen._layout.source = "screenshot"
        screen._layout.content_top = .1
        screen._layout.content_bottom = .8
        screen._client_geometry.return_value = (0, 0, 1408, 852)
        self.assertEqual(WeChatScreen._page_step(screen, 20), 1)
        screen._client_geometry.return_value = (0, 0, 1920, 1200)
        self.assertGreater(WeChatScreen._page_step(screen, 20), 1)

    def test_pixel_prefix_preserves_older_rows_and_rejects_changed_pixels(self):
        from notice_app.vision_frames import pixel_prefix
        def row(text, y):
            r = ScreenText(text)
            r.left, r.top = 12, y
            r.ocr_box = (12, y, 80, y+12)
            return r
        old = Image.new("L", (150, 240), 255)
        ImageDraw.Draw(old).rectangle((20, 50, 23, 58), fill=0)
        new = Image.new("L", old.size, 255)
        new.paste(old, (0, 40))
        previous = [row("测试消息"+str(i), 20+30*i) for i in range(6)]
        older = [row("新增内容", 20)] + [row(str(r), r.top+40) for r in previous[:5]]
        older[2] = row("转录差异", 90)
        args = (older, previous, previous, 40, str, old, new, (0,0,150,240))
        self.assertEqual(pixel_prefix(*args), [older[0], *previous])
        new.putpixel((23,94),255)
        self.assertIsNone(pixel_prefix(*args))

    def test_wrapped_first_line_preserves_all_five_rows(self):
        anchor=["项目负责人需在2027年春季学期开学前完成报名","附表一说明","附表二说明","附表三说明","附表四说明"]
        view=[anchor[0][:5],anchor[0][5:],*anchor[1:]]
        now=datetime(2027,1,2,12)
        self.assertEqual(history_consensus([view,view],anchor,None,now)[0],6)
        changed=[s.replace("2027","2028") for s in view]
        self.assertIsNone(history_consensus([changed,changed],anchor,None,now))

    def test_consensus_requires_two_unique_aligned_results(self):
        now=datetime(2027,1,2,12)
        anchor=["项目甲以书面为准","项目乙请及时提交"]
        view=["09:00",*anchor]
        ctx=anchor_context_for(view,anchor,now)
        self.assertEqual(history_consensus([view,view],anchor,ctx,now)[0],3)
        for bad in ([view],[view,view[1:]],[view,["说明",*view]],
                    [view,view+view],[view,["10:00",*anchor]]):
            self.assertIsNone(history_consensus(bad,anchor,ctx,now))

    def test_centered_time_not_dark_body_text(self):
        im=Image.new("L",(500,200),245)
        d=ImageDraw.Draw(im)
        d.rectangle((212,20,288,32),fill=160)
        d.rectangle((212,60,288,72),fill=10)
        d.rectangle((145,90,221,102),fill=160)
        self.assertEqual(list(time_bands(im,(0,0,500,200),1)),[(212,20,289,33)])

    @patch("notice_app.visual._read_attempt")
    def test_reflow_once_and_drop_old_checkpoint(self,attempt):
        from unittest.mock import Mock
        screen=Mock()
        attempt.side_effect=[VisualError("gap","visual_page_gap"),"loaded"]
        report={}
        result=read_group(screen,{},[],datetime.now(),report=report,checkpoint={"page":2})
        self.assertEqual(result,"loaded")
        self.assertNotIn("checkpoint",attempt.call_args.kwargs)
        self.assertEqual(report["retry_reason"],"visual_page_gap")
        screen.retry_viewport.assert_called_once()

    @patch("notice_app.visual._read_attempt")
    def test_no_retry_on_interruption(self,attempt):
        from unittest.mock import Mock
        screen=Mock()
        attempt.side_effect=VisualError("stop","visual_interrupted")
        with self.assertRaises(VisualError):
            read_group(screen,{},[],datetime.now())
        screen.retry_viewport.assert_not_called()

    def test_earlier_marker_must_be_independently_confirmed(self):
        now=datetime(2027,1,2,12)
        anchor=["示例群消息"]
        ctx=anchor_context_for(["09:00",*anchor],anchor,now)
        marker=ScreenText("08:50")
        lines=[marker,"内容"]
        self.assertIsNone(confirmed_history_boundary(lines,anchor,ctx,now))
        marker.confirmed_time=True
        self.assertEqual(confirmed_history_boundary(lines,anchor,ctx,now),0)
        self.assertIsNone(confirmed_history_boundary(lines,["其他"],ctx,now))
        later=ScreenText("09:10")
        later.confirmed_time=True
        self.assertIsNone(confirmed_history_boundary([later,*lines],anchor,ctx,now))

    def test_displacement_needs_unique_texture(self):
        a=np.random.default_rng(7).integers(0,256,(500,400),dtype=np.uint8)
        self.assertEqual(register(Image.fromarray(a[120:]),Image.fromarray(a[:-120])),120)
        tiled=np.tile(a[:40],(9,1))
        self.assertIsNone(register(Image.fromarray(tiled),Image.fromarray(tiled)))

    def test_cut_cannot_drop_a_distinct_message(self):
        def line(text,y):
            r=ScreenText(text)
            r.top,r.left=y,10
            return r
        first=[line("共同内容",10),line("截止周五",30)]
        older=[line("更早",20),line("共同内容",110)]
        self.assertEqual(splice(older,first,first,100,str),["更早",*first])
        self.assertIsNone(splice(older+[line("延期",120)],first,first,100,str))

    def test_include_unhighlighted_number(self):
        im=Image.new("RGB",(380,100),"white")
        d=ImageDraw.Draw(im)
        d.rectangle((60,44,126,56),fill="green")
        d.rectangle((130,44,136,56),fill="black")
        self.assertEqual(label_band(im,60,50,1),(60,44,137,57))

    @patch("notice_app.vision_frames.recognize")
    def test_conflicting_reads_fail(self,rec):
        rec.side_effect=[("示例1",.99),("示例2",.99)]*2
        self.assertIsNone(consensus(None,(10,20,40,30),1,str,bool))

    def test_time_replay_never_skips_the_matched_block(self):
        now=datetime(2027,1,2,12)
        anchor=["说明本周课程怎样安排","请及时提交","旧结尾"]
        lines=["09:00",*anchor]
        context=anchor_context_for(lines,anchor,now)
        self.assertEqual(verified_time_block(lines[:-1],anchor,context,now),0)
        self.assertIsNone(verified_time_block(lines*2,anchor,context,now))
        self.assertIsNone(verified_time_block(lines,anchor,None,now))
        self.assertIsNone(verified_time_block(lines,anchor[::-1],context,now))
