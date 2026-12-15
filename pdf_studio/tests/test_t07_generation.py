import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import pymupdf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.pdf_engine as eng_mod
from core.pdf_engine import PDFDocumentWrapper


class TestT07RenderGeneration(unittest.TestCase):
    def test_stale_render_not_cached_after_structural_edit(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = os.path.join(td, "doc.pdf")
            d = pymupdf.open()
            d.new_page()
            d.new_page()
            d.save(p)
            d.close()

            w = PDFDocumentWrapper(p)
            orig_apply = eng_mod.apply_reading_mode

            def mutating_apply(img, mode, photo_boxes_px=None):
                w.delete_pages([0])
                return orig_apply(img, mode, photo_boxes_px=photo_boxes_px)

            with patch.object(eng_mod, "apply_reading_mode", side_effect=mutating_apply):
                w.render_page(0, zoom=1.0, reading_mode="light")

            self.assertEqual(len(w._cache), 0)
            w.close()


if __name__ == "__main__":
    unittest.main()
