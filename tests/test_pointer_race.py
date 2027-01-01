"""Offline regressions for the WeChat input guard. No real desktop events."""

import unittest
from unittest.mock import Mock, call, patch

from notice_app import wechat_screen


class TestPointerRace(unittest.TestCase):
    def setUp(self):
        with patch.object(wechat_screen, "ensure_dpi_aware"), patch.object(wechat_screen, "ReadingNotice"):
            self.screen = wechat_screen.WeChatScreen()
        gui = patch.object(wechat_screen, "win32gui")
        self.gui = gui.start()
        self.addCleanup(gui.stop)
        self.gui.GetForegroundWindow.return_value = 10
        self.gui.GetCursorPos.return_value = (52, 51)
        self.screen._main = 10
        self.screen._input_pos = (50, 50)
        self.screen._input_tick = 100
        self.screen._last_input_tick = Mock(return_value=120)
        self.screen._mouse_button = Mock(return_value=False)
        self.screen._move_at = Mock(side_effect=[False, True])
        self.screen._sleep = Mock()
        self.screen._scroll = Mock()

    def test_late_pointer_history_still_requires_a_quiet_interval(self):
        self.screen._check_input()
        sample = call((52, 51), 120)
        self.screen._move_at.assert_has_calls([sample, sample])
        waits = [entry.args[0] for entry in self.screen._sleep.call_args_list]
        self.assertEqual(waits[-1], 0.24)
        self.assertGreater(sum(waits[:-1]), 0)
        self.assertLess(sum(waits[:-1]), 0.24)
        self.assertEqual(self.screen._input_tick, 120)
        self.assertFalse(self.screen._aborted)

    def test_unverified_tick_never_becomes_the_new_baseline(self):
        self.screen._move_at = Mock(return_value=False)
        with self.assertRaises(wechat_screen.Interrupted):
            self.screen._check_input()
        self.assertEqual(self.screen._input_tick, 100)
        self.assertTrue(self.screen._aborted)

    def test_tick_changes_between_clock_and_cursor_reads(self):
        for history, allowed in [([122, 120], True), ([122], False), ([122, 121], False)]:
            with self.subTest(history=history):
                self.screen._aborted = False
                self.screen._input_tick = 100
                self.screen._last_input_tick = Mock(side_effect=[120, 122, 122])
                self.screen._move_at = wechat_screen.WeChatScreen._move_at

                def points(size, point, entries, limit, mode):
                    if point._obj.time == 120:
                        return -1
                    self.assertEqual(point._obj.time, 122)
                    for i, tick in enumerate(history):
                        entries[i].x, entries[i].y, entries[i].time = 52-i, 51, tick
                    return len(history)

                with patch.object(wechat_screen.ctypes.windll.user32, "GetMouseMovePointsEx", points):
                    if allowed:
                        self.screen._check_input()
                        self.assertEqual(self.screen._input_tick, 122)
                    else:
                        with self.assertRaises(wechat_screen.Interrupted):
                            self.screen._check_input()
                        self.assertEqual(self.screen._input_tick, 100)

    def _interrupt_during_resample(self, changed, value):
        def on_wait(seconds):
            self.assertLess(seconds, 0.24)
            changed.return_value = value

        self.screen._sleep.side_effect = on_wait
        with self.assertRaises(wechat_screen.Interrupted):
            self.screen._check_input()
        self.screen._sleep.assert_called()
        self.assertTrue(self.screen._aborted)
        self.assertEqual(self.screen._input_tick, 100)

    def test_button_during_resample_aborts(self):
        self._interrupt_during_resample(self.screen._mouse_button, True)

    def test_foreground_switch_during_resample_aborts(self):
        self._interrupt_during_resample(self.gui.GetForegroundWindow, 11)

    def test_verified_bottom_propagates_interruption_to_current_group(self):
        self.screen._verified_bottom = True
        self.screen._mouse_button.return_value = True
        with self.assertRaises(wechat_screen.Interrupted):
            self.screen._return_to_bottom()
        self.assertTrue(self.screen._aborted)
        self.screen._scroll.assert_not_called()

    def test_idle_time_uses_unsigned_32_bit_milliseconds(self):
        with patch.object(wechat_screen, "ctypes") as api:
            for last, now, expected in (
                (0xFFFFFE00, 0x100, 0.768),
                (0x80000000, -0x80000000 + 300, 0.300),
            ):
                with self.subTest(last=last, now=now):
                    self.screen._last_input_tick.return_value = last
                    api.windll.kernel32.GetTickCount.return_value = now
                    self.assertAlmostEqual(self.screen._user_idle_seconds(), expected)
