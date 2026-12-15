import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ui.pomodoro as pomo_mod
from ui.pomodoro import PomodoroController


class FakeStorage:
    def __init__(self, work_min: int = 50, short_min: int = 10, long_min: int = 15) -> None:
        self._settings = {
            "pomodoro_work_min": work_min,
            "pomodoro_short_min": short_min,
            "pomodoro_long_min": long_min,
            "pomodoro_v2_applied": True,
        }
        self.sessions: list[tuple[str, int]] = []

    def get_settings(self) -> dict:
        return dict(self._settings)

    def update_settings(self, updates: dict) -> None:
        self._settings.update(updates)

    def log_pomodoro_session(self, mode: str, secs: int) -> None:
        self.sessions.append((mode, secs))

    def get_today_pomodoro_count(self) -> int:
        return sum(1 for m, _ in self.sessions if m == "work")


class TestPomodoroController(unittest.TestCase):
    def setUp(self) -> None:
        self.now = [1000.0]
        self._orig_monotonic = pomo_mod.time.monotonic
        pomo_mod.time.monotonic = lambda: self.now[0]

        self.alarm_count = [0]
        self._orig_play_alarm = PomodoroController.play_alarm
        PomodoroController.play_alarm = lambda _self: self.alarm_count.__setitem__(0, self.alarm_count[0] + 1)

    def tearDown(self) -> None:
        pomo_mod.time.monotonic = self._orig_monotonic
        PomodoroController.play_alarm = self._orig_play_alarm

    def advance(self, ctrl: PomodoroController, n: int) -> list[str]:
        ended: list[str] = []
        for _ in range(n):
            self.now[0] += 1.0
            res = ctrl.tick()
            if res is not None:
                ended.append(res)
        return ended

    def test_1_three_cycles(self) -> None:
        st = FakeStorage()
        ctrl = PomodoroController(st)
        ctrl.set_target_cycles(3)
        ctrl.toggle_start_pause()
        collected = self.advance(ctrl, (50 + 10) * 60 * 3)
        self.assertEqual(collected, ["work", "short_break"] * 3)
        self.assertEqual(self.alarm_count[0], 6)
        self.assertFalse(ctrl.running)
        self.assertTrue(ctrl.plan_done)
        self.assertEqual(len(st.sessions), 6)
        self.assertEqual(ctrl.mode, "work")
        self.assertEqual(ctrl.current_cycle, 1)

    def test_2_default_one_cycle(self) -> None:
        st = FakeStorage()
        ctrl = PomodoroController(st)
        ctrl.toggle_start_pause()
        collected = self.advance(ctrl, (50 + 10) * 60)
        self.assertEqual(collected, ["work", "short_break"])
        self.assertEqual(self.alarm_count[0], 2)
        self.assertFalse(ctrl.running)

    def test_3_exact_end_60th_tick(self) -> None:
        st = FakeStorage(work_min=1, short_min=1)
        ctrl = PomodoroController(st)
        ctrl.toggle_start_pause()
        first_59 = self.advance(ctrl, 59)
        self.assertEqual(first_59, [])
        self.now[0] += 1.0
        self.assertEqual(ctrl.tick(), "work")

    def test_4_pause_resume_preserves_remaining(self) -> None:
        st = FakeStorage()
        ctrl = PomodoroController(st)
        ctrl.toggle_start_pause()
        self.advance(ctrl, 100)
        ctrl.toggle_start_pause()  # pause
        rem_at_pause = ctrl.remaining_seconds
        self.now[0] += 500.0
        ctrl.toggle_start_pause()  # resume
        self.assertEqual(ctrl.remaining_seconds, rem_at_pause)

    def test_5_clock_jump_ends_at_most_one_phase(self) -> None:
        st = FakeStorage()
        ctrl = PomodoroController(st)
        ctrl.toggle_start_pause()
        self.now[0] += 50 * 60 + 10 * 60 + 5
        res = ctrl.tick()
        self.assertEqual(res, "work")
        self.assertEqual(ctrl.mode, "short_break")
        self.assertTrue(ctrl.running)
        self.assertEqual(ctrl.remaining_seconds, 600)

    def test_6_set_target_cycles_validation(self) -> None:
        st = FakeStorage()
        ctrl = PomodoroController(st)
        for bad in ("abc", 0, -4, None):
            ctrl.set_target_cycles(bad)
            self.assertEqual(ctrl.target_cycles, 1)
        ctrl.set_target_cycles(99)
        self.assertEqual(ctrl.target_cycles, 20)
        ctrl.toggle_start_pause()
        ctrl.set_target_cycles(5)  # ignored while running
        self.assertEqual(ctrl.target_cycles, 20)

    def test_7_reset_mid_plan(self) -> None:
        st = FakeStorage()
        ctrl = PomodoroController(st)
        ctrl.set_target_cycles(3)
        ctrl.toggle_start_pause()
        self.advance(ctrl, 50 * 60 + 100)
        ctrl.reset()
        self.assertEqual(ctrl.mode, "work")
        self.assertEqual(ctrl.current_cycle, 1)
        self.assertFalse(ctrl.running)
        self.assertEqual(ctrl.remaining_seconds, 3000)

    def test_8_listeners_dedup_and_remove(self) -> None:
        st = FakeStorage()
        ctrl = PomodoroController(st)
        calls = [0]
        def cb() -> None:
            calls[0] += 1
        ctrl.add_listener(cb)
        ctrl.add_listener(cb)
        ctrl.set_target_cycles(2)
        self.assertEqual(calls[0], 1)
        ctrl.remove_listener(cb)
        ctrl.set_target_cycles(3)
        self.assertEqual(calls[0], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
