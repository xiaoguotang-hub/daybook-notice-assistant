"""Acknowledged QQ gaps stop alerting, while still remaining visible in details."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from notice_app.exporter import locator
from notice_app.runtime import RuntimeState
from notice_app.server import AppContext, build_state
from notice_app.store import Store
from notice_app.sync import acknowledge_qq_gap
from notice_parser.config import Settings


class TestAcknowledgedQQGapStatus(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "gap.db")
        self.addCleanup(self.store.close)
        self.settings = Settings(api_key="test", cache_enabled=False)
        self.sid = self.store.add_source(
            source="qq", account_id="test", conversation_id="q",
            conversation_name="测试群",
        )
        self.token = locator({"source_offset": "qq_db:q:group:70"})
        self.ts = int(time.time()) - 3600
        self.store.set_meta(
            f"qq_gaps:{self.sid}", json.dumps({self.token: self.ts})
        )
        self.store.set_meta(
            f"qq_gap_meta:{self.sid}",
            json.dumps({self.token: {
                "error_code": "qq_sender_identity_unavailable",
                "attempts": 3,
            }}),
        )
        self.store.commit_success(
            source_id=self.sid, until=int(time.time()), tasks=[],
            analyzed_message_ids=[],
        )

    def state(self):
        return build_state(
            AppContext(self.store, RuntimeState(), self.settings),
            include_history=False,
        )

    def source(self):
        return next(src for src in self.state()["sources"] if src["id"] == self.sid)

    def test_acknowledged_gap_is_no_longer_pending_or_warned(self):
        pending = self.source()
        self.assertEqual(pending["gap_count"], 1)
        self.assertEqual(pending["gap_times"], [self.ts])
        self.assertEqual(pending["acknowledged_gap_count"], 0)
        self.assertFalse(pending["gap_details"][0]["acknowledged"])

        now = int(time.time())
        self.assertTrue(acknowledge_qq_gap(self.store, self.sid, self.token, now_ts=now))
        acked = self.source()
        self.assertEqual(acked["gap_count"], 0)
        self.assertEqual(acked["gap_times"], [])
        self.assertEqual(acked["acknowledged_gap_count"], 1)
        self.assertEqual(len(acked["gap_details"]), 1)
        self.assertTrue(acked["gap_details"][0]["acknowledged"])
        self.assertGreater(acked["gap_details"][0]["ack_until"], now)
        # Neither the overall warning nor the summary calls this pending.
        self.assertEqual(acked["status"], "ok")

    def test_expired_acknowledgement_counts_as_pending_again(self):
        expired_start = int(time.time()) - 8 * 86400
        self.assertTrue(acknowledge_qq_gap(
            self.store, self.sid, self.token, now_ts=expired_start
        ))
        source = self.source()
        self.assertEqual(source["gap_count"], 1)
        self.assertEqual(source["gap_times"], [self.ts])
        self.assertEqual(source["acknowledged_gap_count"], 0)
        self.assertFalse(source["gap_details"][0]["acknowledged"])


if __name__ == "__main__":
    unittest.main()
