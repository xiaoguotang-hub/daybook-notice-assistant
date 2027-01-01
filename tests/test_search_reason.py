"""Offline search diagnostics survive retries without recording group names or OCR."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from notice_app.store import Store
from notice_app.sync import SyncService
from notice_app.visual import VisualError
from notice_parser.config import Settings
from tests.helpers import FakeDeepSeek
from tests.test_sync import FakeExporter
from tests.test_visual import FakePageScreen, NOW, source


class SearchReasonTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        profile = root / "profile.json"
        profile.write_text("{}", encoding="utf-8")
        self.events = root / "sync-events.jsonl"
        self.store = Store(root / "case.db")
        self.addCleanup(self.store.close)
        self.sid = self.store.add_source(**source("测试群名不应入日志"))
        self.service = SyncService(
            self.store, profile_path=profile, settings=Settings(api_key="fake", cache_enabled=False),
            exporter=FakeExporter([None]), extractor=FakeDeepSeek(lambda *_: []),
            now_func=lambda: NOW.timestamp(),
        )

    def run_cycle(self, *opens, scope="all"):
        screen = FakePageScreen([["10:00", "模拟消息"]])
        screen.open_group = Mock(side_effect=opens)
        result, = self.service.sync_all(
            scope=scope, retry_failed=len(opens) > 1, visual_screen_factory=lambda: screen,
        )
        self.assertEqual(screen.open_group.call_count, len(opens))
        return result

    def traces(self):
        raw = self.events.read_text(encoding="utf-8")
        self.assertNotIn("测试群名不应入日志", raw)
        self.assertNotIn("私密OCR片段", raw)
        rows = [json.loads(line) for line in raw.splitlines()]
        return [r["trace"] for r in rows if "trace" in r]

    def test_retries_and_manual_success_preserve_each_failure(self):
        reasons = ("multiple_rows", "ambiguous_suffix", "scale_conflict",
                   "second_missing", "frame_disagreement", "no_candidate")
        for a, b in zip(reasons[::2], reasons[1::2]):
            result = self.run_cycle(*(VisualError("私密OCR片段", "visual_group_not_found",
                                                  search_reason=r) for r in (a, b)))
            self.assertEqual(result.error_code, "visual_group_not_found")
        self.assertTrue(self.run_cycle(None, scope=f"current:{self.sid}").ok)
        self.assertIsNone(self.store.get_source(self.sid)["state"]["error_message"])
        traces = self.traces()
        self.assertEqual([t.get("search_reason") for t in traces], [*reasons, None])
        self.assertTrue(all("read_ms" in t for t in traces))

    def test_unapproved_values_and_other_errors_have_no_reason(self):
        for value in (None, "私密OCR片段", "multiple_rows ", ["second_missing"], {"a": 1}):
            result = self.run_cycle(VisualError("私密OCR片段", "visual_group_not_found",
                                                search_reason=value))
            self.assertEqual(result.error_code, "visual_group_not_found")
        self.run_cycle(VisualError("私密OCR片段", "visual_title_mismatch", search_reason="multiple_rows"))
        self.assertEqual([t.get("search_reason") for t in self.traces()], [None] * 6)
