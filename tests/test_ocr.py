import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from notice_app.sync_log import Log, recent
from notice_app.visual import read_group, VisualError, layout_join, ScreenText
from tests.test_visual import FakePageScreen, source, NOW


def rows(values, offset):
    out = []
    for k, v in enumerate(values):
        t = ScreenText(v)
        t.left, t.top = 5, offset + 30*k
        out.append(t)
    return out


class TestDiagnostics(unittest.TestCase):
    def test_anchor_with_separator(self):
        head = ["昨天 10:00","历史内容","昨天 11:00","最后一条"]
        report = {}
        screen = FakePageScreen([head+["12:00","新通知"]])
        loaded, _, _ = read_group(screen,source(),["历史内容","最后一条"],NOW,report=report)
        self.assertEqual(report["pages"],1)
        self.assertEqual([e.record["content"] for e in loaded.envelopes],["新通知"])

    def test_recovery(self):
        class Screen(FakePageScreen):
            bridge = FakePageScreen.older
        screen = Screen([["12:00","消息乙"],["无重叠"],["10:00","消息甲","12:00","消息乙"]])
        report = {}
        loaded, _, _ = read_group(screen,source(),[],NOW,report=report)
        self.assertEqual(report["diagnostic"]["retries"],[2])
        self.assertEqual(len(loaded.envelopes),2)

    def test_no_fake_progress(self):
        class Screen(FakePageScreen):
            def bridge(self):
                self.index = 0
        with self.assertRaises(VisualError):
            read_group(Screen([["12:00","消息乙"],["无重叠"]]),source(),[],NOW)

    def test_layout(self):
        values = ["数据分析活动","机器学习讲座","实验设计大赛"]
        previous = rows(values+["新消息"],0)
        older = rows(["旧消息"]+values,0)
        self.assertEqual(layout_join(older,previous,previous),["旧消息"]+previous)
        self.assertIsNone(layout_join(older+rows(["明天截止"],120),previous,previous))
        older[-1].top += 50
        self.assertIsNone(layout_join(older,previous,previous))

    def test_layout_ignores_screen_text_metadata_lost_in_checkpoint(self):
        values = ["数据分析活动", "机器学习讲座", "实验设计大赛"]
        previous = rows(values + ["新消息"], 0)
        older = rows(["旧消息"] + values, 0)
        plain_previous = [str(x) for x in previous]  # JSON round-trip loses .top/.left
        self.assertIsNone(layout_join(older, plain_previous, list(previous)))

    def test_log(self):
        with tempfile.TemporaryDirectory() as d:
            src = dict(source(),id=1)
            store = SimpleNamespace(path=Path(d)/"db",list_sources=lambda:[src])
            log = Log(store.path,"all")
            log.emit(src,"visual_page_gap",trace={"page":5})
            self.assertNotIn(src["conversation_name"],log.path.read_text(encoding="utf8"))
            with log.path.open("a") as f:
                f.write("{")
            self.assertEqual(recent(store)[0]["trace"]["page"],5)
