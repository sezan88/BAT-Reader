"""Pure unit tests for FM1: Windows dark title bar helper."""

from __future__ import annotations

import types
import unittest
from unittest import mock

from ui import win_titlebar


class _FakeWindow:
    def winfo_id(self) -> int:
        return 12345


class TestWinTitlebar(unittest.TestCase):
    def test_apply_dark_titlebar_attr_20(self) -> None:
        calls = []

        class _User32:
            def GetAncestor(self, wid, ga):
                return 99999

            def SetWindowPos(self, hwnd, insert_after, x, y, cx, cy, flags):
                calls.append(("SetWindowPos", hwnd, flags))
                return 1

        class _Dwmapi:
            def DwmSetWindowAttribute(self, hwnd, attr, val_ptr, size):
                calls.append(("DwmSetWindowAttribute", hwnd, attr, size))
                return 0

        fake_windll = types.SimpleNamespace(user32=_User32(), dwmapi=_Dwmapi())
        with mock.patch.object(win_titlebar.sys, "platform", "win32"), \
             mock.patch.object(win_titlebar.ctypes, "windll", fake_windll, create=True):
            ok = win_titlebar.apply_dark_titlebar(_FakeWindow())

        self.assertTrue(ok)
        self.assertEqual(calls[0], ("DwmSetWindowAttribute", 99999, 20, 4))
        self.assertEqual(calls[1], ("SetWindowPos", 99999, win_titlebar._SWP_FLAGS))

    def test_apply_dark_titlebar_fallback_19(self) -> None:
        attrs = []

        class _User32:
            def GetAncestor(self, wid, ga):
                return 555

            def SetWindowPos(self, hwnd, insert_after, x, y, cx, cy, flags):
                return 1

        class _Dwmapi:
            def DwmSetWindowAttribute(self, hwnd, attr, val_ptr, size):
                attrs.append(attr)
                return -1 if attr == 20 else 0

        fake_windll = types.SimpleNamespace(user32=_User32(), dwmapi=_Dwmapi())
        with mock.patch.object(win_titlebar.sys, "platform", "win32"), \
             mock.patch.object(win_titlebar.ctypes, "windll", fake_windll, create=True):
            ok = win_titlebar.apply_dark_titlebar(_FakeWindow())

        self.assertTrue(ok)
        self.assertEqual(attrs, [20, 19])

    def test_apply_dark_titlebar_non_windows_and_exception(self) -> None:
        with mock.patch.object(win_titlebar.sys, "platform", "linux"):
            self.assertFalse(win_titlebar.apply_dark_titlebar(_FakeWindow()))

        fake_windll = types.SimpleNamespace(
            user32=types.SimpleNamespace(GetAncestor=mock.Mock(side_effect=OSError("boom"))),
            dwmapi=types.SimpleNamespace(),
        )
        with mock.patch.object(win_titlebar.sys, "platform", "win32"), \
             mock.patch.object(win_titlebar.ctypes, "windll", fake_windll, create=True):
            self.assertFalse(win_titlebar.apply_dark_titlebar(_FakeWindow()))


if __name__ == "__main__":
    unittest.main()
