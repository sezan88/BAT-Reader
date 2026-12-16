import math
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui.bat_fx import (
    DURATION_S,
    FLAP_FRAMES,
    WATCHDOG_S,
    BatFXHost,
    bat_state,
    make_bat_specs,
    parse_bat_command,
)


class TestBatFXPure(unittest.TestCase):
    def test_constants_and_bat_state_bounds(self):
        self.assertLessEqual(DURATION_S, 0.60)
        self.assertLessEqual(WATCHDOG_S, 0.65)
        for w, h in ((200, 200), (1280, 720), (3840, 2160)):
            s1 = make_bat_specs(w, h, seed=123)
            s2 = make_bat_specs(w, h, seed=123)
            self.assertEqual(s1, s2)
            for sp in s1:
                last_sb = -1
                for i in range(60):
                    t = i * 0.01
                    x, y, sb, ff, tb, vis = bat_state(sp, t)
                    self.assertTrue(math.isfinite(x) and math.isfinite(y))
                    self.assertIn(ff, range(FLAP_FRAMES))
                    self.assertIn(tb, range(5))
                    if vis:
                        self.assertGreaterEqual(sb, last_sb)
                        last_sb = sb
                _, _, _, _, _, vis_end = bat_state(sp, 0.58)
                self.assertFalse(vis_end)

    def test_parse_bat_command(self):
        self.assertEqual(parse_bat_command("QUIT\n"), ("QUIT", None))
        cmd, args = parse_bat_command("PLAY 1700000000000 10 20 1280 720 42\n")
        self.assertEqual(cmd, "PLAY")
        self.assertEqual(args, (1700000000000, 10, 20, 1280, 720, 42))
        for bad in ("", "PLAY 1 2 3", "PLAY abc 0 0 800 600 1", "PLAY 1700000000000 0 0 800 600 1 extra", "X" * 500):
            self.assertEqual(parse_bat_command(bad), ("IGNORE", None))

    def test_host_disabled_non_win32_and_env(self):
        with patch.object(sys, "platform", "linux"):
            with patch("subprocess.Popen", side_effect=AssertionError("should not spawn")):
                h = BatFXHost()
                h.start()
                h.stop()
        with patch.dict(os.environ, {"BATREADER_NO_BATFX": "1"}):
            with patch("subprocess.Popen", side_effect=AssertionError("should not spawn")):
                h = BatFXHost()
                h.start()
                h.stop()

    def test_host_ready_handshake_pending_play_and_states(self):
        import io, time as _t, types

        class FakeRoot:
            def __init__(self, st="normal", vis=True):
                self._st = st
                self._vis = vis

            def state(self):
                return self._st

            def winfo_viewable(self):
                return self._vis

            def winfo_rootx(self):
                return 10

            def winfo_rooty(self):
                return 20

            def winfo_width(self):
                return 1280

            def winfo_height(self):
                return 720

        sent = []
        fake_stdin = types.SimpleNamespace(write=lambda s: sent.append(s), flush=lambda: None, close=lambda: None)
        fake_proc = types.SimpleNamespace(
            pid=999,
            stdin=fake_stdin,
            stdout=io.StringIO("READY\n"),
            poll=lambda: None,
            wait=lambda timeout=0.5: 0,
            kill=lambda: None,
        )
        with patch.object(sys, "platform", "win32"), patch("subprocess.Popen", return_value=fake_proc):
            h = BatFXHost()
            h.start()
            _t.sleep(0.05)
            # iconic skipped
            h.play(FakeRoot("iconic", True))
            self.assertEqual(len(sent), 0)
            # zoomed allowed
            h.play(FakeRoot("zoomed", True))
            self.assertEqual(len(sent), 1)
            self.assertTrue(sent[0].startswith("PLAY "))
            h.stop()


if __name__ == "__main__":
    unittest.main()
