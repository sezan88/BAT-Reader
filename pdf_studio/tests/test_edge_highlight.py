"""Unit tests for Edge-style text highlighting helpers and save/reopen round-trip."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.annotations import HighlightAnnot
from core.pdf_engine import PDFDocumentWrapper
from ui.reader_panel import merge_line_rects, select_words_reading_order


class TestEdgeHighlightHelpers(unittest.TestCase):
    def test_merge_line_rects_groups_same_line(self) -> None:
        rects = [
            (10.0, 10.0, 40.0, 22.0),
            (44.0, 10.5, 80.0, 22.5),
            (10.0, 30.0, 50.0, 42.0),
            (54.0, 30.0, 90.0, 42.0),
        ]
        merged = merge_line_rects(rects)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0], (10.0, 10.0, 80.0, 22.5))
        self.assertEqual(merged[1], (10.0, 30.0, 90.0, 42.0))

    def test_merge_line_rects_empty(self) -> None:
        self.assertEqual(merge_line_rects([]), [])

    def test_select_words_reading_order_forward_and_reverse(self) -> None:
        # Simulated 2-column page in PyMuPDF block/line/word reading order
        words = [
            (10.0, 10.0, 40.0, 20.0, "Col1A"),
            (45.0, 10.0, 80.0, 20.0, "Col1B"),
            (10.0, 25.0, 40.0, 35.0, "Col1C"),
            (200.0, 10.0, 240.0, 20.0, "Col2A"),
            (245.0, 10.0, 285.0, 20.0, "Col2B"),
        ]
        rects_f, text_f = select_words_reading_order(words, (12.0, 15.0), (20.0, 30.0))
        self.assertEqual(text_f, "Col1A Col1B Col1C")
        self.assertEqual(len(rects_f), 3)

        # Reverse drag gives identical reading-order selection
        rects_r, text_r = select_words_reading_order(words, (20.0, 30.0), (12.0, 15.0))
        self.assertEqual(text_r, text_f)
        self.assertEqual(rects_r, rects_f)

    def test_highlight_save_and_reopen_round_trip(self) -> None:
        import pymupdf

        with tempfile.TemporaryDirectory() as td:
            pdf_path = os.path.join(td, "sample.pdf")
            doc = pymupdf.open()
            page = doc.new_page()
            page.insert_text((50, 72), "Hello Edge Highlight World")
            doc.save(pdf_path)
            doc.close()

            w = PDFDocumentWrapper(pdf_path)
            try:
                hl = HighlightAnnot(
                    page=0,
                    rects=merge_line_rects([(50.0, 60.0, 90.0, 74.0), (94.0, 60.0, 140.0, 74.0)]),
                    color="#80DEEA",
                    opacity=0.25,
                )
                w.annotations.add(hl)
                w.save()
            finally:
                w.close()

            w2 = PDFDocumentWrapper(pdf_path)
            annots = w2.annotations.get_page_annotations(0)
            self.assertEqual(len(annots), 1)
            self.assertIsInstance(annots[0], HighlightAnnot)
            self.assertEqual(annots[0].color, "#80DEEA")
            self.assertEqual(annots[0].rects, [(50.0, 60.0, 140.0, 74.0)])
            w2.close()


if __name__ == "__main__":
    unittest.main()
