import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui.app import PDFStudioApp


class FakeTracker:
    def tick(self):
        pass


class FakeApp:
    def __init__(self):
        self.scheduled = []
        self.tracker = FakeTracker()
        self._settings_cache = {"auto_save_enabled": False}
        self._autosave_counter_sec = 0

    def after(self, ms, cb):
        self.scheduled.append((ms, cb.__name__))

    def _refresh_status_bar(self):
        pass

    def _tick_1s(self):
        pass


class TestT01TimerLoop(unittest.TestCase):
    def test_tick_1s_does_not_schedule_pomodoro_loop(self):
        app = FakeApp()
        for _ in range(10):
            PDFStudioApp._tick_1s(app)
        pomo_calls = [c for c in app.scheduled if c[1] == "_pomodoro_loop"]
        self.assertEqual(len(pomo_calls), 0)
        tick_calls = [c for c in app.scheduled if c[1] == "_tick_1s"]
        self.assertEqual(len(tick_calls), 10)


if __name__ == "__main__":
    unittest.main()
