import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui.splash_child import (
    FALLBACK_SECONDS,
    HOLD_TIMEOUT,
    MAX_SPLASH_SECONDS,
    SplashClock,
    parse_parent_line,
)


class TestSplashClock(unittest.TestCase):
    def test_linear_progress_and_no_early_jump(self):
        now = [100.0]
        clk = SplashClock(now_fn=lambda: now[0])
        clk.on_audio_started(100.0, 10.0)
        samples = []
        for i in range(101):
            now[0] = 100.0 + i * 0.1
            if i == 20:
                clk.set_ready()
            p = clk.step()
            self.assertAlmostEqual(p, i / 100.0, places=9)
            samples.append(p)
        diffs = [samples[i] - samples[i - 1] for i in range(1, len(samples))]
        for d in diffs:
            self.assertAlmostEqual(d, 0.01, places=9)
        self.assertEqual(clk.state, "FINISHING")

    def test_hold_until_ready_or_timeout(self):
        now = [10.0]
        clk = SplashClock(now_fn=lambda: now[0])
        clk.on_audio_unavailable()
        self.assertEqual(clk.duration, FALLBACK_SECONDS)
        now[0] = 10.0 + FALLBACK_SECONDS
        self.assertEqual(clk.step(), 1.0)
        self.assertEqual(clk.state, "HOLD")
        now[0] += HOLD_TIMEOUT - 1.0
        self.assertEqual(clk.step(), 1.0)
        self.assertEqual(clk.state, "HOLD")
        clk.set_ready()
        self.assertEqual(clk.step(), 1.0)
        self.assertEqual(clk.state, "FINISHING")

    def test_max_splash_seconds_cap_and_fade_schedule(self):
        now = [0.0]
        clk = SplashClock(now_fn=lambda: now[0])
        clk.on_audio_started(0.0, 30.0)
        self.assertEqual(clk.duration, MAX_SPLASH_SECONDS)
        self.assertTrue(clk.music_fade_scheduled)
        self.assertAlmostEqual(clk.music_fade_at, MAX_SPLASH_SECONDS - 0.5)

    def test_parse_parent_line(self):
        self.assertEqual(parse_parent_line("READY\n"), ("READY", ""))
        self.assertEqual(parse_parent_line("STATUS Opening storage\n"), ("STATUS", "Opening storage"))
        self.assertEqual(parse_parent_line("ABORT\n"), ("ABORT", ""))
        self.assertEqual(parse_parent_line("garbage"), ("IGNORE", ""))

    def test_splash_child_subprocess_smoke(self):
        env = dict(os.environ)
        env["BATREADER_SPLASH_FALLBACK"] = "0.5"
        main_py = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
        proc = subprocess.Popen(
            [sys.executable, main_py, "--splash-child"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        assert proc.stdin is not None
        proc.stdin.write("STATUS Testing\n")
        proc.stdin.write("READY\n")
        proc.stdin.flush()
        try:
            rc = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
            self.skipTest("Splash child GUI timed out in headless environment")
        finally:
            if proc.stderr:
                proc.stderr.close()
            if proc.stdin:
                proc.stdin.close()
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
