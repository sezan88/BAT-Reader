"""Verification tests for RM1: presentation mode completely removed."""

from __future__ import annotations

from collections import defaultdict
import tkinter as tk
import unittest

import ui.app
import ui.icons
from ui.toolbar import ToolState, Toolbar


class TestNoPresentationMode(unittest.TestCase):
    def test_app_and_icons_have_no_presentation_mode(self) -> None:
        self.assertFalse(hasattr(ui.app, "PresentationWindow"))
        self.assertFalse(hasattr(ui.app.PDFStudioApp, "enter_presentation_mode"))
        self.assertFalse(hasattr(ui.app.PDFStudioApp, "_on_presentation_closed"))
        self.assertNotIn("present", ui.icons.ICON_COLORS)

    def test_toolbar_has_no_present_button(self) -> None:
        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"No display available: {exc}")

        try:
            ts = ToolState()
            tb = Toolbar(root, ts, defaultdict(lambda: (lambda *a, **kw: None)))
            self.assertNotIn("present", tb._action_buttons)
            root.update_idletasks()
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
