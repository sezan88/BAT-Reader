import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import pymupdf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.pdf_engine import PDFDocumentWrapper


class TestT08SaveRecovery(unittest.TestCase):
    def test_os_replace_failure_preserves_live_doc_and_dirty(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = os.path.join(td, "doc.pdf")
            d = pymupdf.open()
            d.new_page()
            d.new_page()
            d.save(p)
            d.close()

            w = PDFDocumentWrapper(p)
            w.delete_pages([0])
            self.assertEqual(w.page_count, 1)
            self.assertTrue(w.is_dirty)

            with patch("os.replace", side_effect=PermissionError("locked")), patch("shutil.copyfile", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    w.save()

            self.assertEqual(w.page_count, 1)
            self.assertTrue(w.is_dirty)
            w.close()


if __name__ == "__main__":
    unittest.main()
