"""Pure unit tests for SAVE1: recovery copy on failed replace in PDFDocumentWrapper.save."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest import mock

import pymupdf

from core.annotations import HighlightAnnot
from core.pdf_engine import PDFDocumentWrapper, PDFStudioError


class TestSaveRecovery(unittest.TestCase):
    def _make_pdf(self, path: str, pages: int = 2) -> bytes:
        doc = pymupdf.open()
        for i in range(pages):
            p = doc.new_page(width=300, height=300)
            p.insert_text((30, 50), f"Page {i + 1}")
        doc.save(path)
        doc.close()
        with open(path, "rb") as f:
            return f.read()

    def test_failed_replace_keeps_recovery_copy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = os.path.join(td, "doc.pdf")
            orig_bytes = self._make_pdf(pdf_path, pages=2)
            wrapper = PDFDocumentWrapper(pdf_path)
            try:
                wrapper.annotations.add(
                    HighlightAnnot(page=0, rects=[(20, 30, 120, 60)], color="#FFFF99", opacity=0.5)
                )
                self.assertTrue(wrapper.annotations.dirty)

                real_replace = os.replace

                def fake_replace(src: str, dst: str) -> None:
                    if os.path.abspath(dst) == os.path.abspath(pdf_path):
                        raise PermissionError("locked by viewer")
                    real_replace(src, dst)

                with mock.patch("core.pdf_engine.os.replace", side_effect=fake_replace), \
                     mock.patch("core.pdf_engine.shutil.copyfile", side_effect=PermissionError("locked")), \
                     mock.patch("core.pdf_engine.time.sleep"):
                    with self.assertRaises(PDFStudioError) as ctx:
                        wrapper.save()

                exc = ctx.exception
                self.assertIsNotNone(exc.recovery_path)
                self.assertTrue(os.path.exists(exc.recovery_path))
                self.assertIn(exc.recovery_path, str(exc))
                self.assertTrue(exc.recovery_path.endswith("doc.recovered.pdf"))

                # Recovery file is valid and has the highlight
                rec_doc = pymupdf.open(exc.recovery_path)
                try:
                    self.assertEqual(rec_doc.page_count, 2)
                    self.assertEqual(len(list(rec_doc[0].annots())), 1)
                finally:
                    rec_doc.close()

                # Original file is byte-identical
                with open(pdf_path, "rb") as f:
                    self.assertEqual(f.read(), orig_bytes)

                # Live wrapper keeps edits and dirty flag
                self.assertEqual(wrapper.page_count, 2)
                self.assertTrue(wrapper.annotations.dirty)
            finally:
                wrapper.close()

    def test_name_collision_uses_recovered_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = os.path.join(td, "x.pdf")
            self._make_pdf(pdf_path, pages=1)
            existing = os.path.join(td, "x.recovered.pdf")
            with open(existing, "wb") as f:
                f.write(b"keep-me")

            wrapper = PDFDocumentWrapper(pdf_path)
            try:
                real_replace = os.replace

                def fake_replace(src: str, dst: str) -> None:
                    if os.path.abspath(dst) == os.path.abspath(pdf_path):
                        raise PermissionError("locked")
                    real_replace(src, dst)

                with mock.patch("core.pdf_engine.os.replace", side_effect=fake_replace), \
                     mock.patch("core.pdf_engine.shutil.copyfile", side_effect=PermissionError("locked")), \
                     mock.patch("core.pdf_engine.time.sleep"):
                    with self.assertRaises(PDFStudioError) as ctx:
                        wrapper.save()

                self.assertTrue(ctx.exception.recovery_path.endswith("x.recovered-2.pdf"))
                self.assertTrue(os.path.exists(ctx.exception.recovery_path))
                with open(existing, "rb") as f:
                    self.assertEqual(f.read(), b"keep-me")
            finally:
                wrapper.close()

    def test_keep_recovery_false_deletes_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = os.path.join(td, "auto.pdf")
            self._make_pdf(pdf_path, pages=1)
            wrapper = PDFDocumentWrapper(pdf_path)
            try:
                with mock.patch("core.pdf_engine.os.replace", side_effect=PermissionError("locked")), \
                     mock.patch("core.pdf_engine.shutil.copyfile", side_effect=PermissionError("locked")), \
                     mock.patch("core.pdf_engine.time.sleep"):
                    with self.assertRaises(PDFStudioError) as ctx:
                        wrapper.save(keep_recovery=False)

                self.assertIsNone(ctx.exception.recovery_path)
                self.assertNotIn("recovery", str(ctx.exception).lower())
                self.assertEqual(os.listdir(td), ["auto.pdf"])
            finally:
                wrapper.close()

    def test_failure_before_verify_deletes_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = os.path.join(td, "genfail.pdf")
            self._make_pdf(pdf_path, pages=1)
            wrapper = PDFDocumentWrapper(pdf_path)
            try:
                with mock.patch("pymupdf.Document.save", side_effect=RuntimeError("disk full")):
                    with self.assertRaises(RuntimeError) as ctx:
                        wrapper.save()
                self.assertNotIn("recovery", str(ctx.exception).lower())
                self.assertEqual(os.listdir(td), ["genfail.pdf"])
            finally:
                wrapper.close()

    def test_successful_save_leaves_no_recovery_or_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = os.path.join(td, "ok.pdf")
            self._make_pdf(pdf_path, pages=1)
            wrapper = PDFDocumentWrapper(pdf_path)
            try:
                wrapper.annotations.add(
                    HighlightAnnot(page=0, rects=[(10, 10, 80, 30)], color="#FFFF99", opacity=0.3)
                )
                saved = wrapper.save()
                self.assertEqual(os.path.abspath(saved), os.path.abspath(pdf_path))
                self.assertEqual(os.listdir(td), ["ok.pdf"])
                self.assertFalse(wrapper.annotations.dirty)
            finally:
                wrapper.close()


if __name__ == "__main__":
    unittest.main()
