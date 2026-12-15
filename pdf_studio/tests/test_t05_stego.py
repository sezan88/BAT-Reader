import io
import os
import sys
import tempfile
import unittest

import pymupdf
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.security import scan_pdf_steganography


class TestT05StegoScanner(unittest.TestCase):
    def test_trailing_bytes_after_eof(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "eof.pdf")
            d = pymupdf.open(); d.new_page(); d.save(p); d.close()
            with open(p, "ab") as f:
                f.write(b"HIDDEN_PAYLOAD")
            rep = scan_pdf_steganography(p)
            self.assertEqual(rep.overall_status, "Detected")
            self.assertTrue(any(f.category == "Post-EOF Payload" for f in rep.findings))

    def test_prefix_junk_before_pdf_header(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "poly.pdf")
            d = pymupdf.open(); d.new_page(); d.save(p); d.close()
            raw = open(p, "rb").read()
            with open(p, "wb") as f:
                f.write(b"JUNK_PREFIX_" + raw)
            rep = scan_pdf_steganography(p)
            self.assertNotEqual(rep.overall_status, "Clean")
            self.assertTrue(any("Data before %PDF- header" in f.description for f in rep.findings))

    def test_png_with_icc_profile_not_flagged(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "icc.pdf")
            buf = io.BytesIO()
            Image.new("RGB", (40, 40), (100, 150, 200)).save(buf, format="PNG", icc_profile=b"fake_icc_profile" * 30)
            d = pymupdf.open()
            pg = d.new_page()
            pg.insert_image(pymupdf.Rect(10, 10, 50, 50), stream=buf.getvalue())
            d.save(p); d.close()
            rep = scan_pdf_steganography(p)
            self.assertFalse(any(f.category == "Image Metadata" for f in rep.findings))


if __name__ == "__main__":
    unittest.main()
