from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from notice_app.store import Store
from notice_app.sync import SyncService
from notice_app.visual import (
    VisualError,
    anchor_for,
    anchor_index,
    day_time,
    group_key,
    group_row,
    is_visual,
    load_anchor,
    merge_page,
    read_group,
    same_page,
    to_input,
    valid_title,
)
from notice_parser.config import Settings
from tests.helpers import FakeDeepSeek
from tests.test_sync import FakeExporter, _item

CN = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 24, 15, 0, tzinfo=CN)


class FakePageScreen:
    def __init__(self, pages):
        self.pages = [list(page) for page in pages]
        self.index = 0
        self.opened = []
        self.older_calls = 0
        self.bottom_calls = 0
        self.stop_calls = 0
        self.closed = 0

    def open_group(self, name):
        self.opened.append(name)
        self.index = 0

    def page(self, name):
        return list(self.pages[min(self.index, len(self.pages) - 1)]) if self.pages else []

    def older(self):
        self.older_calls += 1
        self.index += 1

    def bottom_if_safe(self):
        self.bottom_calls += 1
        self.index = 0

    def close(self):
        self.closed += 1


def source(name="示例群"):
    account, room, label = group_row(name)
    return {
        "source": "wechat",
        "account_id": account,
        "conversation_id": room,
        "conversation_name": label,
        "conversation_type": "group",
        "enabled": 1,
    }


class TestVisualParsing(unittest.TestCase):
    def test_markers_titles_and_group_identity(self):
        self.assertEqual(day_time("11 月 25 日 14 ： 36", NOW), datetime(2026, 11, 25, 14, 36, tzinfo=CN))
        self.assertEqual(day_time("1 ] 月 25 日 14 ： 36", NOW), datetime(2026, 11, 25, 14, 36, tzinfo=CN))
        self.assertEqual(day_time("1 2 月 ] 6 日 10 ： 03", NOW), datetime(2026, 12, 16, 10, 3, tzinfo=CN))
        self.assertEqual(day_time("昨天 14:36", NOW), datetime(2026, 12, 23, 14, 36, tzinfo=CN))
        self.assertEqual(day_time("星 日 1 1 ： 37", NOW), datetime(2026, 12, 20, 11, 37, tzinfo=CN))
        self.assertIsNone(day_time("没有时间", NOW))
        self.assertTrue(valid_title("示 例 积 极 群 （ 23 ）", "示例积极群"))
        self.assertFalse(valid_title("示 例 积 极 群", "示例积极群"))
        self.assertTrue(valid_title("示例项目代表 0 04 ）", "示例项目代表"))
        self.assertTrue(valid_title("示例项目代表（l04）", "示例项目代表"))
        self.assertFalse(valid_title("示例项目代表通知群(104)", "示例项目代表"))
        self.assertFalse(valid_title("示例项目代表104", "示例项目代表"))
        self.assertFalse(valid_title("示例项目代表（）", "示例项目代表"))
        self.assertEqual(group_key("2026-2027学年“蓄力领航”计划"), group_key("2026-2027学年“蓄力领航”计划"))
        self.assertTrue(is_visual(source()))
        with self.assertRaises(ValueError):
            group_row("群名\n第二行")

    def test_to_input_never_uses_capture_time_for_untimed_content(self):
        loaded = to_input(source(), ["没有时间的消息", "14:00", "有时间的消息"], 0, NOW)
        self.assertEqual(loaded.message_events, 1)
        self.assertEqual(loaded.envelopes[0].record["content"], "有时间的消息")
        self.assertEqual(loaded.envelopes[0].record["ts"], datetime(2026, 12, 24, 14, 0, tzinfo=CN).timestamp())

    def test_zero_untimed_capture_does_not_advance(self):
        report = {}
        page = ["明天请务必提交电子版材料", "请在截止日期以前完成"]
        loaded, anchor, warning = read_group(FakePageScreen([page]), source(), [], NOW, report=report)
        self.assertFalse(loaded.envelopes)
        self.assertFalse(anchor)
        self.assertIn("缺少发送时间", warning)
        self.assertEqual(report["receipt"]["confidence"], "review")
        self.assertEqual(report["missing"], 2)

    def test_trailing_time_does_not_consume_untimed_messages(self):
        for old in ([], ["上次读到这里"]):
            page = old + ["请提交申请表", "10:00"]
            report = {}
            loaded, anchor, warning = read_group(FakePageScreen([page]), source(), old, NOW, report=report)
            self.assertFalse(loaded.envelopes)
            self.assertEqual(anchor, old)
            self.assertIn("缺少发送时间", warning)
            self.assertGreater(report["receipt"]["warnings"], 0)
            fresh = FakePageScreen([["09:30"] + page])
            recovered, _, _ = read_group(fresh, source(), anchor, NOW)
            self.assertEqual([e.record["content"] for e in recovered.envelopes], ["请提交申请表"])

    def test_merge_requires_real_overlap(self):
        self.assertEqual(merge_page(["A", "B"], ["B", "C"]), (["A", "B", "C"], True))
        self.assertEqual(merge_page(["A", "B"], ["C", "D"]), (["A", "B", "C", "D"], False))
        self.assertTrue(same_page(["A", "B"], ["A", "B"]))
        self.assertTrue(same_page(["12月24日 10:00", "第一屏"], ["12月24日 10:00", "第一屏"]))
        self.assertTrue(same_page(
            ["12月24日 10:00", "消息A", "消息B", "消息C"],
            ["12月24日 10:00", "消息A", "消息B", "消息C？"],
        ))
        self.assertFalse(same_page(["A", "B"], ["A", "C"]))
        self.assertEqual(anchor_index(["x", "A", "B", "C", "new"], ["A", "B", "C"]), 4)
        self.assertEqual(anchor_index(["x", "A", "B", "C", "new"], ["X", "B", "C"]), 4)
        self.assertIsNone(anchor_index(["x", "A", "B", "C", "new"], ["A", "CHANGED", "C"]))
        self.assertIsNone(anchor_index(["x", "A", "B", "new"], ["A", "C", "D"]))

    def test_merge_tolerates_clipped_ocr_at_screen_edges(self):
        # Top line of newer screen clipped/garbled, as real 理论 screenshot:
        # older has the full line at the end of the overlap.
        older = ["旧1", "旧2", "重叠A", "重叠B", "重叠C", "重叠D"]
        newer = ["伊丌1丬丿", "重叠A", "重叠B", "重叠C", "重叠D", "新1"]
        merged, joined = merge_page(older, newer, min_overlap=2)
        self.assertTrue(joined)
        self.assertEqual(merged, ["旧1", "旧2", "重叠A", "重叠B", "重叠C", "重叠D", "新1"])

        # Bottom line of older screen clipped/garbled (real 理论 p1→p2).
        older2 = ["旧1", "旧2", "重叠A", "重叠B", "重叠C", "重叠D", "一．丆乸丿彐"]
        newer2 = ["重叠A", "重叠B", "重叠C", "重叠D"]
        merged2, joined2 = merge_page(older2, newer2, min_overlap=2)
        self.assertTrue(joined2)
        self.assertEqual(merged2, ["旧1", "旧2", "重叠A", "重叠B", "重叠C", "重叠D"])

        # Real saved page-gap pair: 4 top lines were clipped garbage; real
        # overlap was 8 exact lines after skipping them.
        older3 = [f"旧{i}" for i in range(12)] + ["重叠A", "重叠B", "重叠C", "重叠D",
                                                   "重叠E", "重叠F", "重叠G", "重叠H"]
        newer3 = ["乱码一", "乱码二", "乱码三", "乱码四", "重叠A", "重叠B", "重叠C", "重叠D",
                  "重叠E", "重叠F", "重叠G", "重叠H", "新1"]
        merged3, joined3 = merge_page(older3, newer3, min_overlap=2)
        self.assertTrue(joined3)
        self.assertEqual(merged3, [f"旧{i}" for i in range(12)] +
                         ["重叠A", "重叠B", "重叠C", "重叠D", "重叠E", "重叠F", "重叠G", "重叠H", "新1"])

    def test_merge_allows_one_ocr_split_in_a_long_line(self):
        # Real 卓越基础 screenshot: 国际处 -> 国阝示处 (similarity 0.857).
        older = ["旧1", "示例大学国阝示处王示例", "第二条", "第三条"]
        newer = ["示例大学国际处王示例", "第二条", "第三条", "新的"]
        merged, joined = merge_page(older, newer, min_overlap=2)
        self.assertTrue(joined)
        self.assertEqual(merged, ["旧1", "示例大学国际处王示例", "第二条", "第三条", "新的"])

    def test_first_read_stops_at_old_visible_day_and_returns_recent_messages(self):
        pages = [
            ["12月24日 10:00", "请今天下午交表", "12月24日 14:00", "新的通知"],
            ["12月16日 09:00", "很久以前的内容", "12月24日 10:00", "请今天下午交表"],
        ]
        screen = FakePageScreen(pages)
        loaded, anchor, warning = read_group(screen, source(), [], NOW)
        contents = [env.record["content"] for env in loaded.envelopes]
        self.assertEqual(contents, ["请今天下午交表", "新的通知"])
        self.assertEqual(anchor, ["很久以前的内容", "请今天下午交表", "新的通知"])
        self.assertIn("新", "".join(anchor))
        self.assertEqual(warning, "")
        self.assertEqual(screen.bottom_calls, 1)
        self.assertEqual(screen.opened, ["示例群"])

    def test_progress_reports_each_page_with_names_and_line_count(self):
        events = []
        screen = FakePageScreen([
            ["12月24日 10:00", "请今天下午交表", "12月24日 14:00", "新的通知"],
            ["12月16日 09:00", "很久以前的内容", "12月24日 10:00", "请今天下午交表"],
        ])
        read_group(screen, source(), [], NOW, progress=events.append)
        self.assertTrue(any("正在读取「示例群」第 1 屏" in text for text in events))
        self.assertTrue(any("已读取「示例群」第 1 屏（4 行）" in text for text in events))
        self.assertTrue(any("正在读取「示例群」第 2 屏" in text for text in events))

    def test_anchor_read_only_collects_after_previous_anchor(self):
        screen = FakePageScreen([
            ["12月24日 10:00", "旧消息", "12月24日 14:00", "旧锚点",
             "12月24日 15:00", "新的通知"],
        ])
        old_anchor = ["12月24日14:00", "旧锚点"]
        loaded, anchor, _ = read_group(screen, source(), old_anchor, NOW)
        self.assertEqual([env.record["content"] for env in loaded.envelopes], ["新的通知"])
        self.assertEqual(anchor, anchor_for([
            "12月24日 10:00", "旧消息", "12月24日 14:00", "旧锚点",
            "12月24日 15:00", "新的通知",
        ], NOW))
        self.assertEqual(screen.older_calls, 0)

    def test_incremental_lookback_recovers_time_without_replaying_earlier_text(self):
        screen = FakePageScreen([["很早的文字", "上次读到这里", "请提交报告"],
                                 ["12月24日 10:00", "很早的文字", "上次读到这里"]])
        report = {}
        loaded, _, _ = read_group(screen, source(), ["上次读到这里"], NOW,report=report)
        self.assertEqual(screen.older_calls, 1)
        self.assertEqual([e.record["content"] for e in loaded.envelopes], ["请提交报告"])
        self.assertEqual(report["missing"],0)
        screen = FakePageScreen([["上次读到这里", "请提交报告"], ["10:00","完全不相干"]])
        loaded, _, _ = read_group(screen, source(), ["上次读到这里"], NOW,report=report)
        self.assertFalse(loaded.envelopes)
        self.assertEqual(report["clues"][0]["text"],"请提交报告")

    def test_anchor_filters_time_and_ui_noise_and_matches_ocr_variant(self):
        anchor = anchor_for([
            "旧消息", "12月24日 10:00", "昨天 14:00", "请交表",
            "跳转到最新消息", "星日20:55",
        ], NOW)
        self.assertEqual(anchor, ["旧消息", "请交表"])
        lines = ["旧消息", "请交表", "示例大学国阝示处王示例", "第二条", "新的"]
        self.assertEqual(anchor_index(lines, ["示例大学国际处王示例", "第二条"]), 4)
        self.assertEqual(
            anchor_index(["无关内容", "最后一条足够长的独特通知"], ["旧一", "旧二", "最后一条足够长的独特通知"]),
            2,
        )

    def test_page_gap_fails_and_missing_anchor_falls_back_to_7day_window(self):
        screen = FakePageScreen([["12月24日 10:00", "第一屏"], ["12月20日 09:00", "不衔接"]])
        with self.assertRaises(VisualError) as cm:
            read_group(screen, source(), [], NOW)
        self.assertEqual(cm.exception.code, "visual_page_gap")
        self.assertEqual(screen.bottom_calls, 1)

        screen = FakePageScreen([["12月14日 10:00", "过期消息", "12月24日 10:00", "第一屏"]])
        loaded, anchor, warning = read_group(
            screen, source(), ["根本", "不存在", "的锚点"], NOW
        )
        self.assertEqual(len(loaded.envelopes), 1)
        self.assertIn("未找到上次的位置", warning)
        self.assertTrue(anchor)
        self.assertEqual(screen.bottom_calls, 1)

    def test_scroll_that_does_not_move_is_top_not_a_page_gap(self):
        # At the top, OCR can return the same chunk again. That must stop
        # safely rather than raise page_gap.
        screen = FakePageScreen([["12月24日 10:00", "第一屏"]])
        loaded, anchor, warning = read_group(screen, source(), [], NOW)
        self.assertEqual(len(loaded.envelopes), 1)
        self.assertEqual(anchor, anchor_for(["12月24日 10:00", "第一屏"], NOW))
        self.assertEqual(warning, "")
        self.assertGreaterEqual(screen.older_calls, 1)

    def test_top_after_multiple_merges_compares_with_previous_page_not_all_lines(self):
        # Regression: comparing the new chunk to accumulated lines made
        # length mismatch, so reaching the top at page 4 looked like a gap.
        screen = FakePageScreen([
            ["12月24日 12:00", "消息C", "12月24日 13:00", "消息D"],
            ["12月24日 11:00", "消息B", "12月24日 12:00", "消息C"],
            ["12月24日 10:00", "消息A", "12月24日 11:00", "消息B"],
            ["12月24日 10:00", "消息A", "12月24日 11:00", "消息B"],
        ])
        loaded, anchor, warning = read_group(screen, source(), [], NOW)
        self.assertEqual([env.record["content"] for env in loaded.envelopes],
                         ["消息A", "消息B", "消息C", "消息D"])
        self.assertEqual(warning, "")
        # The extra top-check is deliberate: a same_page result is retried
        # once before accepting that the top has been reached.
        self.assertEqual(screen.older_calls, 4)


class TestVisualStoreCommit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "test.db")
        self.addCleanup(self.store.close)
        self.screen = FakePageScreen([
            ["12月24日 10:00", "请在12月26日17:00前提交申请表"],
        ])
        self.source_id = self.store.add_source(**{
            "source": "wechat",
            "account_id": source()["account_id"],
            "conversation_id": source()["conversation_id"],
            "conversation_name": "示例群",
        })
        self.profile = self.root / "profile.json"
        self.profile.write_text("{}", encoding="utf-8")

    def service(self, extractor=None):
        return SyncService(
            self.store,
            profile_path=self.profile,
            settings=Settings(api_key="test", cache_enabled=False),
            exporter=FakeExporter([None]),
            extractor=extractor or FakeDeepSeek(_item),
            now_func=lambda: NOW.timestamp(),
        )

    def test_retry_only_failed_group(self):
        from notice_app import briefing
        self.store.add_source(**source("另一群"))
        opened = []
        def visit(name):
            opened.append(name)
            if name == "示例群" and opened.count(name) == 1:
                raise VisualError("test", "visual_page_gap")
        self.screen.open_group = visit
        results = self.service().sync_all(scope="wechat", visual_screen_factory=lambda:self.screen)
        self.assertEqual(opened, ["示例群","另一群","示例群"])
        self.assertEqual([r.ok for r in results], [True, True])
        last = briefing._read(self.store)["last"]
        self.assertEqual([last[k] for k in ("total","ok","retried","recovered")], [2,2,1,1])

    def test_retry_stops_after_second_failure(self):
        from unittest.mock import Mock
        self.screen.open_group = Mock(side_effect=VisualError("test","visual_empty"))
        results = self.service().sync_all(visual_screen_factory=lambda:self.screen)
        self.assertEqual(self.screen.open_group.call_count,2)
        self.assertEqual([r.error_code for r in results],["visual_empty"])

    def test_retry_model_without_recapture(self):
        attempts = []
        def temporary(payload, call):
            attempts.append(call)
            if len(attempts) == 1:
                raise RuntimeError("offline")
            return _item(payload,call)
        result = self.service(FakeDeepSeek(temporary)).sync_all(visual_screen_factory=lambda:self.screen)[0]
        self.assertTrue(result.ok)
        self.assertEqual(len(attempts),2)
        self.assertEqual(self.screen.opened, ["示例群"])
        self.assertEqual(result.new_messages,1)
        self.assertEqual(len(self.store.list_tasks()),1)

    def test_visual_source_uses_ocr_and_commits_anchor_atomically(self):
        svc = self.service()
        result = svc.sync_visual_source(self.store.get_source(self.source_id), self.screen)
        self.assertTrue(result.ok, result.error_message)
        self.assertEqual(result.new_messages, 1)
        self.assertEqual(self.store.get_source(self.source_id)["state"]["status"], "ok")
        stored = load_anchor(self.store, self.source_id)
        self.assertEqual(stored, anchor_for(["12月24日 10:00", "请在12月26日17:00前提交申请表"], NOW))
        self.assertEqual(len(self.store.list_tasks()), 1)
        self.assertEqual(self.store.list_tasks()[0]["evidence"][0]["platform"], "wechat")

    def test_failed_analysis_keeps_old_anchor_and_pending_message(self):
        class FailingExtractor:
            def complete(self, system_prompt, user_prompt):
                raise RuntimeError("network down")

        svc = self.service()
        svc.sync_visual_source(self.store.get_source(self.source_id), self.screen)
        old_anchor = load_anchor(self.store, self.source_id)
        self.screen.pages = [[
            "12月24日 10:00", "请在12月26日17:00前提交申请表",
            "12月24日 11:00", "请在12月27日17:00前填写新表",
        ]]
        svc.extractor = FailingExtractor()
        result = svc.sync_visual_source(self.store.get_source(self.source_id), self.screen)
        self.assertFalse(result.ok)
        self.assertEqual(load_anchor(self.store, self.source_id), old_anchor)
        pending = self.store.get_pending_messages(self.source_id)
        self.assertEqual(len(pending), 1)
        self.assertIn("填写新表", pending[0].content)
        self.assertEqual(self.store.get_source(self.source_id)["state"]["status"], "error")

    def test_auth_failure_reanalyzes_from_capture_without_reopening_wechat(self):
        from notice_app import coverage, safety
        from notice_parser.client import DeepSeekAuthError

        class AuthThenSuccess:
            def __init__(self):
                self.calls = 0

            def complete(self, system_prompt, user_prompt):
                self.calls += 1
                if self.calls <= 2:
                    raise DeepSeekAuthError("模拟鉴权失败（HTTP 401）")
                return FakeDeepSeek(_item).complete(system_prompt, user_prompt)

        extractor = AuthThenSuccess()
        svc = self.service(extractor)
        opened = []

        def first_screen():
            opened.append("first")
            return self.screen

        first = svc.sync_all(visual_screen_factory=first_screen)[0]
        self.assertFalse(first.ok)
        self.assertEqual(first.error_code, "ai_auth")
        self.assertEqual(opened, ["first"])
        self.assertTrue(safety.has_capture(self.store, self.store.get_source(self.source_id)))
        self.assertEqual(len(self.store.get_pending_messages(self.source_id)), 1)
        self.assertEqual(self.store.list_tasks(), [])
        self.assertFalse(load_anchor(self.store, self.source_id))
        info = coverage.row(self.store, self.store.get_source(self.source_id))
        self.assertEqual(info["error_code"], "ai_auth")
        self.assertTrue(info["analysis_pending"])

        def must_not_reopen():
            raise AssertionError("重新分析不应重新打开微信/创建屏幕")

        second = svc.sync_all(scope="reanalyze", visual_screen_factory=must_not_reopen)[0]
        self.assertFalse(second.ok)
        self.assertEqual(second.error_code, "ai_auth")
        self.assertTrue(safety.has_capture(self.store, self.store.get_source(self.source_id)))
        svc.extractor = FakeDeepSeek(_item)
        third = svc.sync_all(scope="reanalyze", visual_screen_factory=must_not_reopen)[0]
        self.assertTrue(third.ok, third.error_message)
        self.assertEqual(len(self.store.list_tasks()), 1)
        self.assertEqual(self.store.get_pending_messages(self.source_id), [])
        self.assertFalse(safety.has_capture(self.store, self.store.get_source(self.source_id)))
        self.assertFalse(coverage.row(self.store, self.store.get_source(self.source_id))["analysis_pending"])
        self.assertEqual(self.store.get_source(self.source_id)["state"]["status"], "ok")

    def test_capture_survives_interrupt_before_analysis(self):
        from unittest.mock import patch
        svc = self.service()
        with patch.object(svc,"_commit_captured_visual",side_effect=KeyboardInterrupt()), self.assertRaises(KeyboardInterrupt):
            svc.sync_all(visual_screen_factory=lambda:self.screen)
        self.assertFalse(self.store.list_tasks())
        self.assertTrue(self.store.get_meta(f"capture:{self.source_id}"))
        self.assertTrue(self.service().sync_all()[0].ok)
        self.assertEqual(len(self.store.list_tasks()),1)

    def test_restart_after_capture_and_after_analysis(self):
        from unittest.mock import patch
        fake = FakeDeepSeek(_item)
        with patch.object(self.store,"commit_success",side_effect=OSError()):
            self.assertFalse(self.service(fake).sync_all(visual_screen_factory=lambda:self.screen)[0].ok)
        self.assertTrue(self.store.get_meta(f"capture:{self.source_id}"))
        self.assertTrue(self.store.get_meta(f"analysis:{self.source_id}"))
        self.assertFalse(load_anchor(self.store,self.source_id))
        self.store.close()
        self.store = Store(self.root / "test.db")
        self.addCleanup(self.store.close)
        result = self.service(fake).sync_all()[0]
        self.assertTrue(result.ok, result.error_message)
        self.assertIn("恢复",result.warning)
        from notice_app import coverage
        self.assertTrue(coverage.selected(self.store,self.store.get_source(self.source_id),"failed"))
        self.assertTrue(coverage.load(self.store,self.source_id)["lag"])
        self.assertEqual(fake.calls,1)
        self.assertEqual(self.store.conn.execute("SELECT count(*) FROM ai_usage").fetchone()[0],1)
        self.assertEqual(len(self.store.list_tasks()),1)
        self.assertFalse(self.store.get_meta(f"capture:{self.source_id}"))
        self.assertFalse(self.store.get_meta(f"analysis:{self.source_id}"))

    def test_empty_analysis_risk(self):
        screen = FakePageScreen([["13:00","@所有人 请各班团支书务必于12月26日17:00前提交团员名单"]])
        result = self.service(FakeDeepSeek(lambda *_:[])).sync_all(visual_screen_factory=lambda:screen)[0]
        self.assertTrue(result.ok,result.error_message)
        self.assertEqual(self.store.list_tasks()[0]["review_flags"], ["local_risk"])

    def test_current_group_cannot_consume_an_existing_capture(self):
        key = f"capture:{self.source_id}"
        self.store.set_meta(key, "already saved")
        result = self.service().sync_all(scope=f"current:{self.source_id}",
                                         visual_screen_factory=lambda: self.fail("opened WeChat"))
        self.assertEqual(result[0].error_code, "capture_recovery")
        self.assertEqual(self.store.get_meta(key), "already saved")

    def test_current_scope_excludes_other_groups(self):
        from notice_app.visual import group_row
        account, room, label = group_row("另一个群")
        self.store.add_source(source="wechat", account_id=account,
                              conversation_id=room, conversation_name=label)
        result = self.service().sync_all(scope=f"current:{self.source_id}",
                                         visual_screen_factory=lambda: self.screen)
        self.assertEqual([r.source_id for r in result], [self.source_id])
        self.assertTrue(self.screen.current_only)
        self.assertEqual(self.screen.opened, ["示例群"])

    def test_sync_all_routes_visual_sources_through_the_screen_factory(self):
        svc = self.service()
        results = svc.sync_all(include_qq=True, visual_screen_factory=lambda: self.screen)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].ok, results[0].error_message)
        self.assertEqual(svc.exporter.calls, [])
        self.assertEqual(len(self.store.list_tasks()), 1)

    def test_local_clues_recheck_and_ack(self):
        from notice_app.coverage import row
        svc = self.service()
        sid = self.source_id
        self.screen.pages = [["请在12月26日17:00前提交申请表", "[图片]", "闲聊"]]
        result = svc.sync_all(scope="wechat", visual_screen_factory=lambda: self.screen)
        self.assertTrue(result[0].ok)
        self.assertFalse(self.store.list_tasks())
        old = load_anchor(self.store, sid)
        self.assertFalse(old)  # Untimed text remains local and must not move the cursor.
        info = row(self.store, self.store.get_source(sid))
        self.assertEqual(info["missing"], 3)
        self.assertEqual(info["status"], "partial")
        self.assertEqual(len(info["clues"]), 2)
        self.screen.pages = [["12月24日 10:00", "请在12月26日17:00前提交申请表", "11:00", "无关文字"]]
        result = svc.sync_all(scope="suspect", visual_screen_factory=lambda: self.screen)
        self.assertTrue(result[0].ok, result[0].error_message)
        self.assertTrue(self.screen.enhanced_read)
        self.assertEqual(result[0].fetched_messages, 1)
        self.assertEqual(load_anchor(self.store, sid), old)
        for c in info["clues"]:
            self.assertTrue(self.store.acknowledge_visual_clue(sid, c["id"]))
        # One additional untimed line was never recovered. Only explicitly
        # confirming its range can now close this remaining gap.
        after = row(self.store, self.store.get_source(sid))
        self.assertEqual((after["status"],after["missing"],after["clues"]), ("partial",1,[]))
        self.assertTrue(self.store.acknowledge_visual_clue(sid,after["gap_token"]))
        self.assertEqual(row(self.store, self.store.get_source(sid))["status"], "ok")
        self.assertFalse(svc.sync_all(scope="suspect", visual_screen_factory=lambda: self.fail()))

    def test_generic_image_never_matches_unrelated_segment_or_revives_ack(self):
        from notice_app.coverage import row
        sid = self.source_id
        svc = self.service()
        self.screen.pages = [["[图片]", "请明天报名"]]
        svc.sync_all(scope="wechat", visual_screen_factory=lambda:self.screen)
        info = row(self.store,self.store.get_source(sid))
        self.assertTrue(self.store.acknowledge_visual_clue(sid,info["clues"][1]["id"]))
        self.assertFalse(self.store.acknowledge_visual_clue(sid,info["gap_token"]))
        self.screen.pages = [["请明天报名","12月24日 10:00","[图片]","无关段落"]]
        result = svc.sync_all(scope="suspect", visual_screen_factory=lambda:self.screen)
        self.assertEqual((result[0].ok,result[0].fetched_messages),(True,0))
        self.assertEqual(svc.extractor.calls,0)
        self.assertEqual([x["text"] for x in row(self.store,self.store.get_source(sid))["clues"]],["[图片]"])

    def test_abort_is_persistent_and_retry_omits_success_and_qq(self):
        from notice_app.coverage import row
        from notice_app.visual import Interrupted
        svc = self.service()
        self.store.add_source(source="qq", account_id="a", conversation_id="q", conversation_name="QQ")
        ids = [self.source_id]
        for name in ("后一个群", "最后一个群"):
            ids.append(self.store.add_source(**source(name)))
        def visit(name):
            if name == "后一个群":
                raise Interrupted()
        self.screen.open_group = visit
        results = svc.sync_all(scope="wechat", visual_screen_factory=lambda: self.screen)
        self.assertEqual([r.ok for r in results], [True, False, False])
        self.assertEqual([row(self.store, self.store.get_source(i))["status"] for i in ids],
                         ["ok", "failed", "unread"])
        screen = FakePageScreen([["14:00", "新消息"]])
        svc.sync_all(scope="failed", visual_screen_factory=lambda: screen)
        self.assertEqual(screen.opened, ["后一个群", "最后一个群"])
        self.assertEqual(svc.exporter.calls, [])
        self.assertEqual(row(self.store, self.store.get_source(ids[0]))["status"], "ok")

    def test_sync_all_releases_the_screen_before_model_analysis(self):
        svc = self.service()
        closed_at_analysis = []

        def builder(payload, call):
            closed_at_analysis.append(self.screen.closed)
            return _item(payload, call)

        svc.extractor = FakeDeepSeek(builder)
        results = svc.sync_all(visual_screen_factory=lambda: self.screen)
        self.assertTrue(results[0].ok, results[0].error_message)
        self.assertEqual(closed_at_analysis, [1])
        self.assertEqual(self.screen.closed, 1)


if __name__ == "__main__":
    unittest.main()
