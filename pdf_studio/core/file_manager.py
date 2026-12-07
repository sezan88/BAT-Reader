"""File operations: merge, split, extract, and high-DPI page image export."""

from __future__ import annotations

import logging
import os
from typing import Callable, List, Optional, Tuple

import pymupdf
from PIL import Image
from pypdf import PdfReader, PdfWriter

from core.pdf_engine import PDFStudioError

logger = logging.getLogger("pdf_studio.file_manager")

ProgressCallback = Optional[Callable[[float, str], None]]


def validate_pdf_path(path: str) -> str:
    """Validate that path exists, is a readable PDF file, and return abspath."""
    abs_path = os.path.abspath(path)
    if not os.path.isfile(abs_path):
        raise PDFStudioError(f"File does not exist: {abs_path}")
    if not os.access(abs_path, os.R_OK):
        raise PDFStudioError(f"Permission denied reading: {abs_path}")
    with open(abs_path, "rb") as f:
        header = f.read(5)
    if header != b"%PDF-":
        raise PDFStudioError(f"Invalid PDF file header in '{os.path.basename(abs_path)}'.")
    return abs_path


def get_pdf_preview_info(path: str, thumb_width: int = 96) -> Tuple[int, Image.Image]:
    """Return (page_count, first_page_thumbnail) for merge/split preview UI."""
    abs_path = validate_pdf_path(path)
    doc = pymupdf.open(abs_path)
    try:
        count = doc.page_count
        if count == 0:
            raise PDFStudioError(f"'{os.path.basename(abs_path)}' has 0 pages.")
        page = doc[0]
        scale = max(0.08, min(0.5, thumb_width / max(1.0, page.rect.width)))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        return count, img
    finally:
        doc.close()


def merge_pdfs(
    input_paths: List[str],
    output_path: str,
    progress_cb: ProgressCallback = None,
) -> str:
    """Merge multiple PDF files in order using pypdf."""
    if len(input_paths) < 2:
        raise PDFStudioError("Select at least two PDF files to merge.")

    writer = PdfWriter()
    total = len(input_paths)

    try:
        for idx, path in enumerate(input_paths):
            valid_path = validate_pdf_path(path)
            if progress_cb:
                progress_cb(idx / total, f"Reading {os.path.basename(valid_path)}...")
            reader = PdfReader(valid_path)
            if reader.is_encrypted:
                try:
                    reader.decrypt("")
                except Exception as exc:
                    raise PDFStudioError(
                        f"Cannot merge encrypted PDF: {os.path.basename(valid_path)}"
                    ) from exc
            for page in reader.pages:
                writer.add_page(page)

        if progress_cb:
            progress_cb(0.9, "Writing merged PDF...")

        out_abs = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(out_abs) or ".", exist_ok=True)
        with open(out_abs, "wb") as out_f:
            writer.write(out_f)

        if progress_cb:
            progress_cb(1.0, "Merge complete!")
        return out_abs
    except PDFStudioError:
        raise
    except PermissionError as exc:
        raise PDFStudioError(
            f"Permission denied writing to '{output_path}'. Close any app using it."
        ) from exc
    except Exception as exc:
        logger.exception("Merge failed")
        raise PDFStudioError(f"Failed to merge PDFs: {exc}") from exc


def split_pdf(
    input_path: str,
    ranges: List[Tuple[int, int]],
    output_dir: str,
    base_name: Optional[str] = None,
    progress_cb: ProgressCallback = None,
) -> List[str]:
    """Split a PDF into multiple range PDFs using pypdf (1-based inclusive ranges)."""
    valid_path = validate_pdf_path(input_path)
    if not ranges:
        raise PDFStudioError("Specify at least one page range to split.")

    try:
        reader = PdfReader(valid_path)
        if reader.is_encrypted:
            reader.decrypt("")
        total_pages = len(reader.pages)
        os.makedirs(output_dir, exist_ok=True)
        stem = base_name or os.path.splitext(os.path.basename(valid_path))[0]
        created_files: List[str] = []

        for idx, (start_1, end_1) in enumerate(ranges):
            if start_1 < 1 or end_1 > total_pages or start_1 > end_1:
                raise PDFStudioError(
                    f"Invalid page range {start_1}-{end_1}. Document has {total_pages} pages."
                )
            if progress_cb:
                progress_cb(idx / len(ranges), f"Splitting pages {start_1}-{end_1}...")

            writer = PdfWriter()
            for pno in range(start_1 - 1, end_1):
                writer.add_page(reader.pages[pno])

            out_name = f"{stem}_pages_{start_1}-{end_1}.pdf"
            out_path = os.path.join(output_dir, out_name)
            with open(out_path, "wb") as out_f:
                writer.write(out_f)
            created_files.append(out_path)

        if progress_cb:
            progress_cb(1.0, f"Created {len(created_files)} PDF file(s).")
        return created_files
    except PDFStudioError:
        raise
    except PermissionError as exc:
        raise PDFStudioError(f"Permission denied writing split files: {exc}") from exc
    except Exception as exc:
        logger.exception("Split failed")
        raise PDFStudioError(f"Failed to split PDF: {exc}") from exc


def extract_single_page(input_path: str, page_index_0: int, output_path: str) -> str:
    """Extract one page (0-based) to a standalone PDF using pypdf."""
    valid_path = validate_pdf_path(input_path)
    reader = PdfReader(valid_path)
    if not (0 <= page_index_0 < len(reader.pages)):
        raise PDFStudioError(f"Page {page_index_0 + 1} out of range.")
    writer = PdfWriter()
    writer.add_page(reader.pages[page_index_0])
    out_abs = os.path.abspath(output_path)
    with open(out_abs, "wb") as f:
        writer.write(f)
    return out_abs


def export_page_as_image(
    doc_wrapper: "PDFDocumentWrapper",
    page_index_0: int,
    output_path: str,
    dpi: int = 150,
    fmt: str = "PNG",
    progress_cb: ProgressCallback = None,
) -> str:
    """Render a PDF page at specified DPI (72, 150, 300) and save via Pillow."""
    from core.pdf_engine import PDFDocumentWrapper  # local type guard

    _ = PDFDocumentWrapper
    if dpi not in (72, 150, 300):
        dpi = max(72, min(600, int(dpi)))

    if progress_cb:
        progress_cb(0.2, f"Rendering page {page_index_0 + 1} at {dpi} DPI...")

    zoom = dpi / 72.0
    try:
        with doc_wrapper._lock:
            if not (0 <= page_index_0 < doc_wrapper._doc.page_count):
                raise PDFStudioError(f"Page {page_index_0 + 1} out of range.")
            page = doc_wrapper._doc[page_index_0]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

        if progress_cb:
            progress_cb(0.7, f"Encoding {fmt.upper()} image...")

        out_abs = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(out_abs) or ".", exist_ok=True)
        pil_fmt = "JPEG" if fmt.upper() in ("JPG", "JPEG") else "PNG"
        if pil_fmt == "JPEG":
            img.save(out_abs, format="JPEG", quality=95, dpi=(dpi, dpi))
        else:
            img.save(out_abs, format="PNG", dpi=(dpi, dpi))

        if progress_cb:
            progress_cb(1.0, "Export complete!")
        return out_abs
    except PDFStudioError:
        raise
    except PermissionError as exc:
        raise PDFStudioError(f"Permission denied saving image '{output_path}': {exc}") from exc
    except Exception as exc:
        logger.exception("Image export failed")
        raise PDFStudioError(f"Failed to export page as image: {exc}") from exc
