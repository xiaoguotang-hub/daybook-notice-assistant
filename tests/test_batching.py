from __future__ import annotations

import unittest

from notice_parser.batching import build_batches

from tests.helpers import make_message


class TestBatching(unittest.TestCase):
    def test_char_limited_windows_do_not_degenerate_into_one_message_shifts(self):
        messages = [
            make_message("甲" * 20, id=f"m_{index:02d}", ts_local=f"2026-09-07T10:{index:02d}:00+08:00")
            for index in range(10)
        ]
        # Each window fits five 20-char messages. With overlap=4, the effective
        # overlap must be capped at half the window (2), so we need three
        # windows: 0-4, 3-7, 6-9.
        batches = build_batches(messages, max_messages=10, max_chars=100, overlap_messages=4)
        self.assertEqual(len(batches), 3)
        self.assertEqual([m.id for m in batches[0].messages], [f"m_{i:02d}" for i in range(5)])
        self.assertEqual([m.id for m in batches[-1].messages], [f"m_{i:02d}" for i in range(6, 10)])
        seen = {m.id for batch in batches for m in batch.messages}
        self.assertEqual(seen, {m.id for m in messages})

    def test_oversized_single_message_is_kept_intact(self):
        big = make_message("长" * 500, id="m_big")
        small = make_message("短", id="m_small", ts_local="2026-09-07T10:35:00+08:00")
        batches = build_batches([big, small], max_messages=10, max_chars=50, overlap_messages=1)
        self.assertEqual(batches[0].messages[0].content, "长" * 500)
        self.assertEqual(batches[0].messages[0].id, "m_big")
        self.assertTrue(all(m.id in {"m_big", "m_small"} for batch in batches for m in batch.messages))


if __name__ == "__main__":
    unittest.main()

