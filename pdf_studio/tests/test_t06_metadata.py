import glob
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import pymupdf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.security import read_pdf_metadata, strip_pdf_metadata


class TestT06MetadataStrip(unittest.TestCase):
    def test_strip_all_removes_custom_embfile_and_xmp(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "in.pdf")
            dst = os.path.join(td, "out.pdf")
            d = pymupdf.open()
            d.new_page()
            d.set_metadata({"title": "Secret Title", "author": "Alice"})
            d.set_xml_metadata("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>")
            d.embfile_add("pdf_studio_annotations.json", buffer_=b"[]")
            info_xref = d.xref_get_key(-1, "Info")
            if info_xref[0] == "xref":
                d.xref_set_key(int(info_xref[1].split()[0]), "CustomTag", "(SecretCustom)")
            d.save(src)
            d.close()

            strip_pdf_metadata(src, dst, fields_to_strip=None)
            v = pymupdf.open(dst)
            self.assertEqual(v.embfile_count(), 0)
            self.assertEqual(v.get_xml_metadata(), "")
            self.assertEqual(v.metadata.get("title", ""), "")
            v.close()
            rm = read_pdf_metadata(dst)
            self.assertEqual(rm["custom"], "")
            self.assertEqual(rm["embedded_files"], "")

    def test_same_path_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "same.pdf")
            d = pymupdf.open(); d.new_page(); d.save(src); d.close()
            with self.assertRaises(ValueError):
                strip_pdf_metadata(src, src)

    def test_failure_leaves_original_untouched_and_removes_temp(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "in.pdf")
            dst = os.path.join(td, "out.pdf")
            d = pymupdf.open(); d.new_page(); d.save(src); d.close()
            orig_bytes = open(src, "rb").read()
            with patch("os.replace", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    strip_pdf_metadata(src, dst, fields_to_strip=None)
            self.assertEqual(open(src, "rb").read(), orig_bytes)
            self.assertFalse(os.path.exists(dst))
            self.assertEqual(glob.glob(os.path.join(td, ".strip_*.pdf")), [])


if __name__ == "__main__":
    unittest.main()
