import os
import sys
import tempfile
import tkinter as tk
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui.splash import Splash, build_gradient_strip, eased_progress, resolve_asset
from ui.splash_sound import SplashSound


class TestSplashPure(unittest.TestCase):
    def test_eased_progress_monotonic_and_caps(self):
        p = 0.0
        for step in range(1, 20):
            nxt = eased_progress(p, 0.5, step * 0.2, 2.6, 0.2)
            self.assertGreaterEqual(nxt, p)
            self.assertLessEqual(nxt, 0.5)
            self.assertLessEqual(nxt, (step * 0.2) / 2.6 + 1e-9)
            p = nxt
        self.assertEqual(eased_progress(0.5, 0.5, 1.0, 2.6, 0.0), 0.5)
        self.assertLess(eased_progress(0.5, 1.0, 2.0, 2.6, 100.0), 1.0)
        self.assertEqual(eased_progress(0.997, 1.0, 2.6, 2.6, 1.0), 1.0)

    def test_build_gradient_strip(self):
        strip = build_gradient_strip(100, 8)
        self.assertEqual(strip.mode, "RGB")
        self.assertEqual(strip.size, (200, 8))
        c0 = strip.getpixel((0, 4))
        c_wrap = strip.getpixel((100, 4))
        self.assertEqual(c0, c_wrap)
        self.assertLess(min(c0), 160)

    def test_resolve_asset_missing_returns_none(self):
        self.assertIsNone(resolve_asset("assets", "does_not_exist_12345.png"))

    def test_splash_sound_with_fake_pygame(self):
        calls = []
        fake_music = types.SimpleNamespace(
            load=lambda p: calls.append(("load", p)),
            set_volume=lambda v: calls.append(("vol", v)),
            play=lambda loops=0: calls.append(("play", loops)),
            fadeout=lambda ms: calls.append(("fadeout", ms)),
            unload=lambda: calls.append(("unload",)),
            stop=lambda: calls.append(("stop",)),
        )
        inited = [False]
        fake_mixer = types.SimpleNamespace(
            get_init=lambda: inited[0],
            init=lambda: (inited.__setitem__(0, True), calls.append(("init",))),
            quit=lambda: calls.append(("quit",)),
            music=fake_music,
        )
        fake_pygame = types.SimpleNamespace(mixer=fake_mixer)
        with tempfile.TemporaryDirectory() as td:
            mp3 = os.path.join(td, "loading.mp3")
            with open(mp3, "wb") as f:
                f.write(b"ID3")
            with patch.dict(sys.modules, {"pygame": fake_pygame}), patch(
                "ui.splash_sound._resolve_sound_path", return_value=mp3
            ):
                SplashSound.start()
                import time
                time.sleep(0.1)
                SplashSound.stop(200)
                time.sleep(0.35)
        names = [c[0] for c in calls]
        self.assertIn("init", names)
        self.assertIn("load", names)
        self.assertIn("play", names)
        self.assertIn("fadeout", names)
        self.assertIn("unload", names)
        self.assertNotIn("quit", names)


class TestSplashGUI(unittest.TestCase):
    def test_snapshot_state_roundtrip(self):
        try:
            s1 = Splash()
        except tk.TclError:
            self.skipTest("No display available")
            return
        try:
            s1.set_target(0.42, "Loading...")
            s1._shown = 0.25
            s1._hue = 0.33
            snap = s1.snapshot()
            s2 = Splash(master=s1.win, state=snap)
            self.assertAlmostEqual(s2._shown, 0.25)
            self.assertAlmostEqual(s2._hue, 0.33)
            self.assertAlmostEqual(s2._target, 0.42)
            s2.close()
        finally:
            s1.close()


if __name__ == "__main__":
    unittest.main()
