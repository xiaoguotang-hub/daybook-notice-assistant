from __future__ import annotations

import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

from notice_app.exporter import QQInput, locator
from notice_app.store import Store
from notice_app import safety
from notice_app.sync import (
    SyncService, acknowledge_qq_gap, read_qq_gap_entries, read_qq_gaps,
)
from notice_app.visual import (
    Interrupted, anchor_context_for, checkpoint_page_same, merge_page, read_group,
    resume_index, same_page,
)
from notice_parser.config import Settings
from tests.helpers import FakeDeepSeek
from tests.test_visual import FakePageScreen, NOW, source


class TestAnchorEvidenceAndReceipt(unittest.TestCase):
    def test_short_suffix_or_single_line_needs_matching_time_context(self):
        notice = "请全体同学明天上午九点前提交报名表"
        anchor = ["旧通知甲", "旧通知乙", notice]
        lines = ["12月24日 12:00", "新消息甲", notice, "新消息乙"]
        diagnostic = {}
        self.assertIsNone(resume_index(lines, anchor, NOW, diagnostic))
        self.assertEqual(diagnostic["anchor_match"]["grade"], "single")
        self.assertIn("anchor_rejected", diagnostic)

        context = anchor_context_for(lines, anchor, NOW, end=3)
        self.assertEqual(context["time"], "2026-12-24T12:00:00+08:00")
        self.assertEqual(resume_index(lines, anchor, NOW, anchor_context=context), 3)
        stale = dict(context, time="2026-12-23T12:00:00+08:00")
        self.assertIsNone(resume_index(lines, anchor, NOW, anchor_context=stale))

    def test_time_only_overlap_does_not_prove_a_page_boundary(self):
        evidence = {}
        _, joined = merge_page(["10:00", "11:00"], ["10:00", "11:00"], min_overlap=2,
                               now=NOW, evidence=evidence)
        self.assertFalse(joined)

    def test_group_read_emits_evidence_receipt(self):
        report = {}
        loaded, _, _ = read_group(
            FakePageScreen([["12月24日 10:00", "请提交申请表"]]), source(), [], NOW, report=report
        )
        receipt = report["receipt"]
        self.assertGreaterEqual(receipt["pages"], 1)
        self.assertEqual(receipt["captured"], 1)
        self.assertEqual(receipt["anchor_grade"], "first")
        self.assertEqual(receipt["confidence"], "high")
        self.assertEqual(len(loaded.envelopes), 1)

    def test_rejected_weak_candidate_does_not_taint_later_full_match_receipt(self):
        notice = "请全体同学明天上午九点前提交报名表"
        anchor = ["旧通知甲", "旧通知乙", notice]
        diagnostic = {}
        self.assertIsNone(resume_index(
            ["12月24日 12:00", "无关", notice], anchor, NOW, diagnostic))
        self.assertIn("anchor_rejected", diagnostic)
        self.assertEqual(resume_index(
            ["12月24日 12:00", "旧通知甲", "旧通知乙", notice, "新消息"], anchor, NOW, diagnostic),
            4)
        self.assertNotIn("anchor_rejected", diagnostic)

    def test_full_anchor_context_rejects_same_text_at_another_time(self):
        anchor = ["通知一", "通知二", "通知三"]
        base = ["12月24日 12:00", *anchor, "后续"]
        context = anchor_context_for(base, anchor, NOW, end=len(base))
        wrong_time = ["12月24日 11:00", *anchor, "后续"]
        diagnostic = {}
        self.assertIsNone(resume_index(wrong_time, anchor, NOW, diagnostic, anchor_context=context))
        self.assertEqual(diagnostic["anchor_rejected"]["grade"], "full")
        self.assertEqual(resume_index(base, anchor, NOW, anchor_context=context), 4)

    def test_anchor_context_round_trip_still_accepts_the_same_location(self):
        pages = [["12月24日 12:00", "消息C", "12月24日 13:00", "消息D"],
                 ["12月24日 11:00", "消息B", "12月24日 12:00", "消息C"]]
        report = {}
        _, anchor, _ = read_group(FakePageScreen(pages), source(), [], NOW, report=report)
        second = {}
        loaded, _, _ = read_group(FakePageScreen(pages), source(), anchor, NOW,
                                  report=second, anchor_context=report["anchor_context"])
        self.assertEqual(second["diagnostic"]["anchor_match"]["context_verified"], True)
        self.assertEqual(loaded.envelopes, [])


class BreakAfterPage(FakePageScreen):
    def older(self):
        raise Interrupted()


class TestReadCheckpoint(unittest.TestCase):
    def pages(self):
        return [
            ["12月24日 12:00", "消息C", "12月24日 13:00", "消息D"],
            ["12月24日 11:00", "消息B", "12月24日 12:00", "消息C"],
            ["12月24日 10:00", "消息A", "12月24日 11:00", "消息B"],
        ]

    def test_interrupted_read_resumes_after_last_verified_page(self):
        base, _, _ = read_group(FakePageScreen(self.pages()), source(), ["消息B"], NOW)
        saved = {}
        with self.assertRaises(Interrupted):
            read_group(BreakAfterPage(self.pages()), source(), ["消息B"], NOW,
                       save_checkpoint=lambda snapshot: saved.update(snapshot))
        self.assertEqual(saved["page"], 0)
        report = {}
        loaded, _, _ = read_group(FakePageScreen(self.pages()), source(), ["消息B"], NOW,
                                  report=report, checkpoint=saved)
        self.assertEqual(report["checkpoint"], "resumed")
        self.assertTrue(report["receipt"]["resumed"])
        self.assertEqual([(e.record["content"], e.record["ts"]) for e in loaded.envelopes],
                         [(e.record["content"], e.record["ts"]) for e in base.envelopes])

    def test_stale_checkpoint_is_discarded_when_new_message_changed_bottom(self):
        saved = {}
        with self.assertRaises(Interrupted):
            read_group(BreakAfterPage(self.pages()), source(), ["消息B"], NOW,
                       save_checkpoint=lambda snapshot: saved.update(snapshot))
        changed = [self.pages()[0] + ["12月24日 14:00", "新到达的通知"],
                   self.pages()[1], self.pages()[2]]
        report = {}
        loaded, _, _ = read_group(FakePageScreen(changed), source(), ["消息B"], NOW,
                                  report=report, checkpoint=saved)
        self.assertEqual(report["checkpoint"], "discarded")
        self.assertIn("新到达的通知", [e.record["content"] for e in loaded.envelopes])

    def test_checkpoint_validation_rejects_a_long_page_with_one_new_line(self):
        old = ["12月24日 12:00"] + ["普通消息"] * 25
        new = old + ["你好"]
        self.assertTrue(same_page(old, new))
        self.assertFalse(checkpoint_page_same(old, new))

    def test_corrupt_checkpoint_is_discarded(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Store(Path(tmp.name) / "case.db")
        self.addCleanup(store.close)
        sid = store.add_source(**source("坏检查点群"))
        store.set_meta(f"visual_read_checkpoint:{sid}", json.dumps({
            "version": 1, "group": [source("坏检查点群")[k] for k in
                                     ("account_id", "conversation_id", "conversation_name")],
            "snapshot": {"page": -1},
        }))
        self.assertIsNone(safety.load_read_checkpoint(store, source("坏检查点群") | {"id": sid}))
        self.assertIsNone(store.get_meta(f"visual_read_checkpoint:{sid}"))


class QQService:
    def __init__(self, test):
        self.test = test
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "case.db")
        test.addCleanup(self.store.close)
        self.profile = self.root / "profile.json"
        self.profile.write_text("{}", encoding="utf8")
        self.clock = int(NOW.timestamp())
        self.sid = self.store.add_source(source="qq", account_id="test", conversation_id="q",
                                         conversation_name="测试")
        self.old = self.clock - 1000
        self.token = locator({"source_offset": "qq_db:test:group:70"})
        self.key = f"qq_gaps:{self.sid}"
        self.store.set_meta(self.key, json.dumps({self.token: self.old}))
        self.store.commit_success(source_id=self.sid, until=self.clock, tasks=[],
                                  analyzed_message_ids=[])

    def service(self, exporter):
        return SyncService(self.store, profile_path=self.profile,
                           settings=Settings(api_key="test", cache_enabled=False),
                           exporter=exporter, extractor=FakeDeepSeek(lambda *_: []),
                           now_func=lambda: self.clock)


class TestQQGapLedger(unittest.TestCase):
    def test_old_integer_ledger_still_loads_with_empty_metadata_defaults(self):
        q = QQService(self)
        entry = read_qq_gap_entries(q.store, q.sid)[q.token]
        self.assertEqual(entry["ts"], q.old)
        self.assertEqual(entry["attempts"], 0)
        self.assertEqual(entry["error_code"], "")

    def test_gap_reason_and_backoff_are_persisted_without_changing_ledger_shape(self):
        q = QQService(self)
        fake = Mock()
        fake.timeout = 120
        gap_reason = {q.token: "qq_body_unavailable"}
        fake.receive_once = Mock(side_effect=[
            None, QQInput([], "ndjson", 0, 0, "qq", {q.token: q.old}, gap_reason),
            None, None, None,
        ])
        svc = q.service(fake)
        result = svc.sync_all()[0]
        self.assertTrue(result.ok)
        self.assertEqual(json.loads(q.store.get_meta(q.key)), {q.token: q.old})
        entries = read_qq_gap_entries(q.store, q.sid)
        self.assertEqual(entries[q.token]["error_code"], "qq_body_unavailable")
        self.assertEqual(entries[q.token]["attempts"], 1)
        self.assertEqual(entries[q.token]["next_retry"], q.clock + 3600)

        # Normal sync during backoff still reads the new window, but does not
        # hit the same old second again.
        before = fake.receive_once.call_count
        self.assertTrue(svc.sync_all()[0].ok)
        self.assertEqual(fake.receive_once.call_count, before + 1)
        self.assertNotEqual(fake.receive_once.call_args.kwargs["since"], q.old)

        # Manual "仅补读异常 QQ 群" bypasses backoff and tries it once more.
        self.assertTrue(svc.sync_all(scope="qq_review")[0].ok)
        self.assertEqual(fake.receive_once.call_args.kwargs["since"], q.old)
        self.assertEqual(fake.receive_once.call_args.kwargs["until"], q.old + 1)
        entries = read_qq_gap_entries(q.store, q.sid)
        self.assertEqual(entries[q.token]["attempts"], 2)

    def test_manual_ack_keeps_gap_but_skips_automatic_recheck(self):
        q = QQService(self)
        fake = Mock()
        fake.timeout = 120
        fake.receive_once = Mock(side_effect=[None, None, None])
        svc = q.service(fake)
        self.assertTrue(svc.sync_all(scope="qq_review")[0].ok)
        self.assertEqual(fake.receive_once.call_count, 2)
        self.assertTrue(acknowledge_qq_gap(q.store, q.sid, q.token, now_ts=q.clock))
        self.assertEqual(read_qq_gaps(q.store, q.sid), {q.token: q.old})
        entry = read_qq_gap_entries(q.store, q.sid)[q.token]
        self.assertTrue(entry["ack_until"] > q.clock)
        self.assertTrue(svc.sync_all(scope="qq_review")[0].ok)
        self.assertEqual(fake.receive_once.call_count, 3)


if __name__ == "__main__":
    unittest.main()
