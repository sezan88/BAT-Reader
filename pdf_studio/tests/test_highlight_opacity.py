"""Tests for highlighter opacity slider, clamping, persistence, and PDF baking."""

from __future__ import annotations

from collections import defaultdict
import os
import tempfile
import tkinter as tk
import unittest

import pymupdf

from core.annotations import HighlightAnnot
from core.pdf_engine import PDFDocumentWrapper
from ui.toolbar import (
    ToolState,
    Toolbar,
    clamp_highlight_opacity,
    format_opacity_percent,
)


class TestHighlightOpacityPure(unittest.TestCase):
    def test_clamp_highlight_opacity(self) -> None:
        self.assertEqual(clamp_highlight_opacity(0.2), 0.2)
        self.assertEqual(clamp_highlight_opacity(0.0), 0.1)
        self.assertEqual(clamp_highlight_opacity(5), 0.8)
        self.assertEqual(clamp_highlight_opacity(0.33), 0.35)
        self.assertEqual(clamp_highlight_opacity(0.7999), 0.8)
        for bad in (float("nan"), float("inf"), float("-inf"), "abc", None, True):
            self.assertEqual(clamp_highlight_opacity(bad), 0.2, msg=f"bad={bad!r}")

    def test_tool_state_default(self) -> None:
        ts = ToolState()
        self.assertEqual(ts.highlight_opacity, 0.20)

    def test_format_opacity_percent(self) -> None:
        self.assertEqual(format_opacity_percent(0.2), "20%")
        self.assertEqual(format_opacity_percent(0.65), "65%")

    def test_highlight_annot_round_trip_and_hostile(self) -> None:
        hl = HighlightAnnot(page=0, rects=[(10.0, 20.0, 100.0, 40.0)], opacity=0.35)
        rt = HighlightAnnot.from_dict(hl.to_dict())
        self.assertAlmostEqual(rt.opacity, 0.35, places=4)

        self.assertEqual(HighlightAnnot.from_dict({"page": 0, "rects": [], "opacity": "nan"}).opacity, 0.20)
        self.assertEqual(HighlightAnnot.from_dict({"page": 0, "rects": [], "opacity": -1}).opacity, 0.05)
        self.assertEqual(HighlightAnnot.from_dict({"page": 0, "rects": [], "opacity": 7}).opacity, 1.0)
        self.assertEqual(HighlightAnnot.from_dict({"page": 0, "rects": []}).opacity, 0.20)

    def test_pdf_bake_preserves_opacity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = os.path.join(td, "hl_test.pdf")
            doc = pymupdf.open()
            page = doc.new_page(width=400, height=400)
            page.insert_text((50, 50), "Hello BATREADER")
            doc.save(pdf_path)
            doc.close()

            wrapper = PDFDocumentWrapper(pdf_path)
            try:
                wrapper.annotations.add(
                    HighlightAnnot(page=0, rects=[(40, 35, 180, 60)], color="#FFFF99", opacity=0.50)
                )
                wrapper.annotations.add(
                    HighlightAnnot(page=0, rects=[(40, 80, 180, 105)], color="#A5F3FC", opacity=0.20)
                )
                wrapper.save()
            finally:
                wrapper.close()

            reopened = pymupdf.open(pdf_path)
            try:
                annots = list(reopened[0].annots())
                opacities = sorted(round(float(a.opacity), 2) for a in annots)
                self.assertEqual(opacities, [0.20, 0.50])
            finally:
                reopened.close()


class TestHighlightOpacityDisplay(unittest.TestCase):
    def test_toolbar_slider_and_tool_switch(self) -> None:
        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"No display available: {exc}")

        try:
            ts = ToolState()
            tb = Toolbar(root, ts, defaultdict(lambda: (lambda *a, **kw: None)))
            tb.set_active_tool("highlighter")
            root.update_idletasks()

            tb._hl_opacity_slider.set(55)
            tb._hl_opacity_slider._command(55)
            self.assertEqual(ts.highlight_opacity, 0.55)
            self.assertEqual(tb._hl_opacity_label.cget("text"), "55%")

            tb.set_active_tool("pen")
            tb.set_active_tool("highlighter")
            root.update_idletasks()
            self.assertEqual(int(round(tb._hl_opacity_slider.get())), 55)
            self.assertEqual(tb._hl_opacity_label.cget("text"), "55%")
        finally:
            root.destroy()

    def test_reader_creates_highlight_with_tool_state_opacity(self) -> None:
        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"No display available: {exc}")

        from ui.reader_panel import ReaderPanel

        with tempfile.TemporaryDirectory() as td:
            pdf_path = os.path.join(td, "r_test.pdf")
            doc = pymupdf.open()
            doc.new_page(width=400, height=400)
            doc.save(pdf_path)
            doc.close()

            wrapper = PDFDocumentWrapper(pdf_path)
            try:
                ts = ToolState()
                rp = ReaderPanel(root, ts)
                rp.set_document(wrapper)
                root.update_idletasks()

                # Default 0.20
                ts.active_tool = "highlighter"
                rp._drag_mode = "draw_highlight"
                rp._drag_page = 0
                rp._drag_start_pdf = (10.0, 10.0)

                class _Evt:
                    def __init__(self, x: int, y: int) -> None:
                        self.x = x
                        self.y = y

                rp._on_mouse_up(_Evt(100, 50))
                hls = [a for a in wrapper.annotations.all_annotations() if isinstance(a, HighlightAnnot)]
                self.assertEqual(len(hls), 1)
                self.assertEqual(hls[0].opacity, 0.20)

                # Custom 0.55
                ts.highlight_opacity = 0.55
                rp._drag_mode = "draw_highlight"
                rp._drag_page = 0
                rp._drag_start_pdf = (10.0, 70.0)
                rp._on_mouse_up(_Evt(100, 110))
                hls = [a for a in wrapper.annotations.all_annotations() if isinstance(a, HighlightAnnot)]
                self.assertEqual(len(hls), 2)
                self.assertEqual(hls[1].opacity, 0.55)
            finally:
                wrapper.close()
                root.destroy()


if __name__ == "__main__":
    unittest.main()
