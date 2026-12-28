from __future__ import annotations

import unittest
from pathlib import Path

from notice_parser.ingest import load_input, normalize_records


FIXTURES = Path(__file__).parent / "fixtures"


class TestIngest(unittest.TestCase):
    def test_wechat_export_is_normalised_and_media_is_not_silently_dropped(self):
        loaded = load_input(FIXTURES / "wechat_messages.json")
        self.assertEqual(loaded.file_format, "json")
        self.assertEqual(loaded.source_hint, "wechat")
        self.assertEqual(loaded.message_events, 6)

        messages, unresolved, stats = normalize_records(loaded)
        self.assertEqual(stats.selected_messages, 4)
        self.assertEqual(stats.skipped_non_group, 1)
        self.assertEqual(stats.skipped_media_placeholder, 1)
        self.assertEqual(len(unresolved), 1)
        self.assertEqual(unresolved[0].reason, "media_placeholder")
        self.assertEqual(unresolved[0].conversation_name, "XX学院2022级通知群")

        first = messages[0]
        self.assertEqual(first.source, "wechat")
        self.assertEqual(first.conversation_id, "20001@chatroom")
        self.assertEqual(first.conversation_type, "group")
        self.assertEqual(first.conversation_name, "XX学院2022级通知群")
        self.assertEqual(first.sender_name, "王老师")
        self.assertIs(first.is_self, False)
        self.assertEqual(first.ts_iso, "2026-09-07T10:32:00+08:00")
        self.assertTrue(first.id.startswith("m_"))
        self.assertIn("奖学金", first.content)
        self.assertTrue(any("更正" in m.content for m in messages))
        self.assertTrue(any("班会" in m.content for m in messages))

    def test_include_direct_is_opt_in_and_messages_ids_are_stable(self):
        loaded = load_input(FIXTURES / "wechat_messages.json")
        only_groups, _, _ = normalize_records(loaded)
        with_direct, _, stats = normalize_records(loaded, include_direct=True)
        self.assertEqual(stats.skipped_non_group, 0)
        self.assertEqual(len(with_direct), 5)
        self.assertFalse(any(m.conversation_type == "direct" for m in only_groups))
        self.assertTrue(any(m.content == "明天一起吃饭吗？" for m in with_direct))
        again, _, _ = normalize_records(load_input(FIXTURES / "wechat_messages.json"))
        self.assertEqual([m.id for m in again], [m.id for m in only_groups])

    def test_qq_export_shape_and_conversation_filter(self):
        loaded = load_input(FIXTURES / "qq_messages.json")
        self.assertEqual(loaded.source_hint, "qq")
        messages, unresolved, stats = normalize_records(loaded)
        self.assertEqual(stats.selected_messages, 4)
        self.assertEqual(stats.skipped_non_group, 1)
        self.assertEqual(unresolved, [])
        self.assertTrue(all(m.source == "qq" for m in messages))
        self.assertTrue(any("辅导员陈老师" == m.sender_name for m in messages))
        self.assertTrue(any(m.conversation_name == "概率论课程群" for m in messages))
        self.assertTrue(all(m.is_self is False for m in messages))

        filtered, _, stats2 = normalize_records(loaded, conversation_filters=["概率论"])
        self.assertEqual(len(filtered), 1)
        self.assertIn("概率论第二章作业", filtered[0].content)
        self.assertEqual(stats2.skipped_conversation_filter, 3)

    def test_receive_ndjson_uses_event_source_and_ignores_window_end(self):
        loaded = load_input(FIXTURES / "receive_sample.ndjson", source_hint="wechat")
        self.assertEqual(loaded.file_format, "ndjson")
        self.assertEqual(loaded.ignored_events, 1)
        messages, _, stats = normalize_records(loaded)
        self.assertEqual(stats.selected_messages, 2)
        self.assertTrue(all(m.source == "wechat" for m in messages))
        self.assertEqual(messages[0].conversation_id, "55555@chatroom")
        self.assertNotEqual(messages[0].id, messages[1].id)
        self.assertEqual(messages[0].ts_iso, "2026-09-11T09:00:00+08:00")
        self.assertEqual(messages[0].sender_name, "王老师")


if __name__ == "__main__":
    unittest.main()

