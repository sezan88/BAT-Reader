"""Tests for SRCH1/SRCH2: search bar moved into Toolbar context bar."""

from __future__ import annotations

from collections import defaultdict
import os
import tempfile
import tkinter as tk
import unittest

import pymupdf

from core.pdf_engine import PDFDocumentWrapper
from ui.reader_panel import ReaderPanel
from ui.toolbar import ToolState, Toolbar


class TestToolbarSearchBar(unittest.TestCase):
    def test_search_ui_in_toolbar_and_query_dedup(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No display available: {exc}")

        root.geometry("1280x600+40+40")
        with tempfile.TemporaryDirectory() as td:
            pdf_path = os.path.join(td, "srch.pdf")
            doc = pymupdf.open()
            p = doc.new_page(width=400, height=400)
            p.insert_text((40, 60), "alpha first match")
            p.insert_text((40, 120), "alpha second match")
            p.insert_text((40, 180), "alpha third match")
            doc.save(pdf_path)
            doc.close()

            wrapper = PDFDocumentWrapper(pdf_path)
            try:
                ts = ToolState()
                tb = Toolbar(root, ts, defaultdict(lambda: (lambda *a, **kw: None)))
                tb.pack(fill="x")
                rp = ReaderPanel(root, ts)
                rp.pack(fill="both", expand=True)
                rp.set_document(wrapper)
                rp.search_host = tb

                class _Adapter:
                    def set_query(self, q: str) -> None:
                        rp.set_search_query(q)

                    def next(self) -> None:
                        rp.search_next()

                    def prev(self) -> None:
                        rp.search_prev()

                    def hide(self) -> None:
                        rp.hide_search()

                    def focus_canvas(self) -> None:
                        rp.canvas.focus_set()

                tb._search_host = _Adapter()
                tb.set_document_state(True, page_num=0, page_count=1)
                root.update()

                # No third bar on ReaderPanel
                self.assertFalse(hasattr(rp, "search_bar"))
                self.assertFalse(hasattr(rp, "search_entry"))
                self.assertFalse(hasattr(rp, "search_count_lbl"))

                y_before = rp.canvas_wrap.winfo_rooty()
                rp.show_search()
                root.update()
                y_after = rp.canvas_wrap.winfo_rooty()
                self.assertLessEqual(abs(y_after - y_before), 1)
                self.assertTrue(rp.search_visible())
                self.assertIsNotNone(tb._search_entry)

                # Query + dedup
                rp.set_search_query("alpha")
                self.assertEqual(tb._search_count_lbl.cget("text"), "1 of 3")
                rp.search_next()
                self.assertEqual(tb._search_count_lbl.cget("text"), "2 of 3")
                # Same query must NOT reset index
                rp.set_search_query("alpha")
                self.assertEqual(tb._search_count_lbl.cget("text"), "2 of 3")
                rp.search_prev()
                self.assertEqual(tb._search_count_lbl.cget("text"), "1 of 3")

                # Rebuild survival across tool switch
                tb._search_state["query"] = "alpha"
                tb.set_active_tool("highlighter")
                tb.set_active_tool("arrow")
                root.update()
                self.assertEqual(tb._search_entry.get(), "alpha")
                self.assertEqual(tb._search_count_lbl.cget("text"), "1 of 3")

                # Close clears matches and removes group
                tb._close_search_from_ui()
                root.update()
                self.assertFalse(rp.search_visible())
                self.assertIsNone(tb._search_entry)
                self.assertEqual(rp._search_matches, [])
            finally:
                wrapper.close()
                root.destroy()


if __name__ == "__main__":
    unittest.main()
