from datetime import datetime
import unittest
from unittest.mock import patch
import numpy as np
from PIL import Image, ImageDraw
from notice_app.vision_frames import register, splice, label_band, consensus, time_bands
from notice_app.visual import read_group, VisualError, history_consensus
from notice_app.visual import ScreenText, verified_time_block, anchor_context_for, confirmed_history_boundary


class FrameTests(unittest.TestCase):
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
