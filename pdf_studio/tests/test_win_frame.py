"""Tests for TB1: ui/win_frame.py CustomFrame prototype."""

from __future__ import annotations

import os
import sys
import tkinter as tk
import unittest
from unittest import mock

from ui import win_frame


class TestWinFramePure(unittest.TestCase):
    def test_hex_to_colorref_bgr(self) -> None:
        # #112233 -> R=0x11, G=0x22, B=0x33 -> COLORREF 0x332211
        self.assertEqual(win_frame._hex_to_colorref("#112233"), 0x332211)
        self.assertIsNone(win_frame._hex_to_colorref("bad"))

    def test_darken_hex(self) -> None:
        self.assertEqual(win_frame._darken_hex("#646464", 0.5), "#323232")
        self.assertEqual(win_frame._darken_hex("nothex", 0.5), "nothex")

    def test_kill_switch_disables_attach(self) -> None:
        class _Dummy:
            def update_idletasks(self) -> None:
                pass

        cf = win_frame.CustomFrame(_Dummy())  # type: ignore[arg-type]
        with mock.patch.dict(os.environ, {"BATREADER_NATIVE_TITLEBAR": "1"}):
            self.assertFalse(cf.attach())
            self.assertFalse(cf.is_attached)

    def test_non_windows_attach_is_noop(self) -> None:
        class _Dummy:
            pass

        cf = win_frame.CustomFrame(_Dummy())  # type: ignore[arg-type]
        with mock.patch.object(win_frame.sys, "platform", "linux"):
            self.assertFalse(cf.attach())
            self.assertEqual(win_frame.get_window_dpi(0), 96)
            self.assertEqual(win_frame.get_top_resize_thickness(0), 0)


@unittest.skipUnless(sys.platform == "win32", "Windows-only CustomFrame selftest")
class TestWinFrameSelftest(unittest.TestCase):
    def test_selftest_checks(self) -> None:
        try:
            probe = tk.Tk()
            probe.destroy()
        except tk.TclError as exc:
            self.skipTest(f"No display available: {exc}")

        res = win_frame.run_selftest()
        self.assertNotIn("error", res, msg=res.get("error"))
        checks = res.get("checks", {})
        for key in "abcdefg":
            self.assertIn(key, checks)
            self.assertEqual(
                checks[key]["status"],
                "pass",
                msg=f"Check ({key}) failed: {checks[key]}",
            )


if __name__ == "__main__":
    unittest.main()
