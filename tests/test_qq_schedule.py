"""Exercise the real worker loop: one automatic cycle per Windows logon, then manual only."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from notice_app.exporter import ExporterError
from notice_app.runtime import RuntimeState
from notice_app.store import Store
from notice_app.sync import SyncService
from notice_app.worker import SyncWorker
from notice_parser.config import Settings
from tests.test_sync import FakeExporter, NOW


class TestQQSchedule(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.db"
        self.store = Store(self.db)
        self.addCleanup(lambda: self.store.close())
        self.qq = self.add_source("qq")
        self.exporter = FakeExporter([None] * 20)

    def add_source(self, platform):
        return self.store.add_source(
            source=platform,
            account_id="demo",
            conversation_id="room",
            conversation_name="课程群",
        )

    def service(self):
        return SyncService(
            self.store,
            profile_path=self.db.with_suffix(".json"),
            settings=Settings(api_key="test", cache_enabled=False),
            exporter=self.exporter,
            now_func=lambda: NOW,
        )

    def platforms(self):
        return [call["source"] for call in self.exporter.calls]

    def start_worker(self, worker):
        worker.start()
        if not worker.wait_idle(3.0):
            worker.stop()
            worker.join(timeout=2.0)
            self.fail("worker did not become idle")

    def stop_worker(self, worker):
        worker.stop()
        worker.join(timeout=2.0)
        self.assertFalse(worker.is_alive())

    def test_new_logon_syncs_once_then_waits_for_explicit_trigger(self):
        current = ["first"]
        with patch("notice_app.worker.windows_logon_id", side_effect=lambda: current[0]):
            runtime = RuntimeState()
            worker = SyncWorker(self.store, self.service(), runtime)
            worker.start()
            if not worker.wait_idle(3.0):
                worker.stop()
                worker.join(timeout=2.0)
                self.fail("worker did not become idle after the logon cycle")
            self.assertEqual(self.platforms(), ["qq"])
            # No timer woke the worker; it is really waiting.
            time.sleep(0.15)
            self.assertEqual(self.platforms(), ["qq"])
            self.assertEqual(runtime.snapshot()["phase"], "manual")
            worker.trigger()
            if not worker.wait_idle(3.0):
                worker.stop()
                worker.join(timeout=2.0)
                self.fail("manual trigger did not finish")
            self.assertEqual(self.platforms(), ["qq", "qq"])
            self.stop_worker(worker)

            # Restart in the same Windows logon session: no automatic QQ read.
            worker2 = SyncWorker(self.store, self.service(), RuntimeState())
            self.start_worker(worker2)
            self.assertEqual(self.platforms(), ["qq", "qq"])
            self.stop_worker(worker2)

            # A new Windows logon gets exactly one new automatic attempt.
            current[0] = "second"
            worker3 = SyncWorker(self.store, self.service(), RuntimeState())
            self.start_worker(worker3)
            self.assertEqual(self.platforms(), ["qq", "qq", "qq"])
            self.stop_worker(worker3)

    def test_logon_retries_once_then_waits_for_manual(self):
        exporter = self.exporter
        exporter.pages = [ExporterError("timeout","timeout"), ExporterError("timeout","timeout"), None]
        with patch("notice_app.worker.windows_logon_id", return_value="first"):
            runtime = RuntimeState()
            worker = SyncWorker(self.store, self.service(), runtime)
            self.start_worker(worker)
            self.assertEqual(self.platforms(), ["qq","qq"])
            self.assertIsNone(self.store.get_source(self.qq)["state"]["last_until"])
            self.assertIn("失败", runtime.snapshot()["last_error"])
            time.sleep(0.12)
            self.assertEqual(self.platforms(), ["qq","qq"])
            worker.trigger()
            self.assertTrue(worker.wait_idle(3.0))
            self.assertEqual(self.platforms(), ["qq","qq","qq"])
            self.assertEqual(self.store.get_source(self.qq)["state"]["last_until"], NOW)
            self.stop_worker(worker)

    def test_unknown_logon_defaults_to_manual(self):
        with patch("notice_app.worker.windows_logon_id", return_value=None):
            runtime = RuntimeState()
            worker = SyncWorker(self.store, self.service(), runtime)
            self.start_worker(worker)
            self.assertEqual(self.platforms(), [])
            self.assertTrue(runtime.snapshot()["qq_logon_warning"])
            worker.trigger()
            if not worker.wait_idle(3.0):
                worker.stop()
                worker.join(timeout=2.0)
                self.fail("manual trigger did not finish")
            self.assertEqual(self.platforms(), ["qq"])
            self.stop_worker(worker)

    def test_visual_source_is_only_used_with_an_explicit_or_logon_cycle(self):
        # Use a white-box service stub to assert how the worker wires the
        # visual screen factory, without touching a real desktop.
        from notice_app.visual import VISUAL_ACCOUNT

        self.store.add_source(
            source="wechat",
            account_id=VISUAL_ACCOUNT,
            conversation_id="visual_test",
            conversation_name="视觉群",
        )
        seen = []
        service = self.service()

        def fake_sync_all(*, include_qq=True, visual_screen_factory=None, progress=None):
            seen.append((include_qq, callable(visual_screen_factory)))
            return []

        service.sync_all = fake_sync_all
        sent = []

        def fake_factory(stop_event):
            sent.append(stop_event)
            return object()

        with patch("notice_app.worker.windows_logon_id", return_value="first"):
            runtime = RuntimeState()
            worker = SyncWorker(self.store, service, runtime, screen_factory=fake_factory)
            self.start_worker(worker)
            self.assertEqual(seen, [(True, True)])
            self.stop_worker(worker)
            self.store.set_source_enabled(self.qq, False)
            worker2 = SyncWorker(self.store, service, runtime, screen_factory=fake_factory)
            self.start_worker(worker2)
            # same logon -> no automatic cycle
            self.assertEqual(len(seen), 1)
            worker2.trigger()
            if not worker2.wait_idle(3.0):
                worker2.stop()
                worker2.join(timeout=2.0)
                self.fail("manual visual cycle did not finish")
            self.assertEqual(seen[-1], (True, True))
            self.stop_worker(worker2)

    def test_logon_cycle_gets_long_wechat_ready_timeout_manual_does_not(self):
        from notice_app.worker import LOGON_SCREEN_READY_TIMEOUT, MANUAL_SCREEN_READY_TIMEOUT

        seen = []
        with patch("notice_app.worker.windows_logon_id", return_value="first"):
            worker = SyncWorker(self.store, self.service(), RuntimeState())
            self.assertEqual(worker._screen_ready_timeout, MANUAL_SCREEN_READY_TIMEOUT)

            def fake_cycle(*, include_qq):
                seen.append(worker._screen_ready_timeout)

            worker._run_cycle = fake_cycle
            self.start_worker(worker)
            self.assertEqual(seen, [LOGON_SCREEN_READY_TIMEOUT])
            worker.trigger()
            if not worker.wait_idle(3.0):
                worker.stop()
                worker.join(timeout=2.0)
                self.fail("manual cycle did not finish")
            self.assertEqual(seen, [LOGON_SCREEN_READY_TIMEOUT, MANUAL_SCREEN_READY_TIMEOUT])
            self.stop_worker(worker)

        with patch("notice_app.wechat_screen.WeChatScreen") as screen_cls:
            worker._new_screen()
            screen_cls.assert_called_once_with(
                stop_event=worker._visual_stop, ready_timeout=MANUAL_SCREEN_READY_TIMEOUT
            )


if __name__ == "__main__":
    unittest.main()
