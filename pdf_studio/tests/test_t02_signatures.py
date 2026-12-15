import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.security import _validate_byterange


class TestT02ValidateByteRange(unittest.TestCase):
    def _make_pdf_with_gap(self, contents: bytes, trailing: bytes = b"") -> bytes:
        part1 = b"%PDF-1.7\n1 0 obj << /Contents "
        gap = b"<" + contents.hex().encode("ascii") + b">"
        part2 = b" >> endobj\n%%EOF" + trailing
        return part1 + gap + part2

    def test_valid_covers_whole_file(self):
        c = b"\x30\x82\x00\x04\x00\x00"
        pdf = self._make_pdf_with_gap(c)
        part1_len = len(b"%PDF-1.7\n1 0 obj << /Contents ")
        gap_len = len(b"<" + c.hex().encode("ascii") + b">")
        o2 = part1_len + gap_len
        l2 = len(pdf) - o2
        ok, reason, whole = _validate_byterange(len(pdf), [0, part1_len, o2, l2], c, pdf)
        self.assertTrue(ok, reason)
        self.assertTrue(whole)

    def test_appended_bytes(self):
        c = b"\x30\x82\x00\x04"
        pdf = self._make_pdf_with_gap(c, trailing=b"\n%extra")
        part1_len = len(b"%PDF-1.7\n1 0 obj << /Contents ")
        gap_len = len(b"<" + c.hex().encode("ascii") + b">")
        o2 = part1_len + gap_len
        l2 = len(pdf) - o2 - len(b"\n%extra")
        ok, _, whole = _validate_byterange(len(pdf), [0, part1_len, o2, l2], c, pdf)
        self.assertTrue(ok)
        self.assertFalse(whole)

    def test_o1_nonzero(self):
        pdf = b"0123456789"
        ok, _, _ = _validate_byterange(len(pdf), [1, 2, 5, 5], b"", pdf)
        self.assertFalse(ok)

    def test_gap_not_hex(self):
        pdf = b"%PDF-1.7<ZZZZ>%%EOF"
        ok, _, _ = _validate_byterange(len(pdf), [0, 8, 14, 5], b"\x00\x00", pdf)
        self.assertFalse(ok)

    def test_gap_contents_mismatch(self):
        pdf = b"%PDF-1.7<AABB>%%EOF"
        ok, _, _ = _validate_byterange(len(pdf), [0, 8, 14, 5], b"\xCC\xDD", pdf)
        self.assertFalse(ok)

    def test_o2_l2_exceeds_len(self):
        pdf = b"%PDF-1.7<AABB>%%EOF"
        ok, _, _ = _validate_byterange(len(pdf), [0, 8, 14, 100], b"\xAA\xBB", pdf)
        self.assertFalse(ok)

    def test_negative_values(self):
        pdf = b"%PDF-1.7<AABB>%%EOF"
        ok, _, _ = _validate_byterange(len(pdf), [0, -1, 14, 5], b"\xAA\xBB", pdf)
        self.assertFalse(ok)

    def test_overlapping_ranges(self):
        pdf = b"%PDF-1.7<AABB>%%EOF"
        ok, _, _ = _validate_byterange(len(pdf), [0, 10, 8, 5], b"\xAA\xBB", pdf)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
