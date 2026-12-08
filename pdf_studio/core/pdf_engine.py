"""PyMuPDF-backed PDF engine with LRU page cache, Pillow reading modes, and undo/redo."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pymupdf
from PIL import Image

from core.annotations import (
    AnnotationManager,
    HighlightAnnot,
    ImageAnnot,
    PenStrokeAnnot,
    ShapeAnnot,
    StickyNoteAnnot,
    TextBoxAnnot,
    hex_to_rgb_float,
    smooth_bezier_points,
)

logger = logging.getLogger("pdf_studio.pdf_engine")

EMBEDDED_ANNOT_NAME = "pdf_studio_annotations.json"
MAX_PAGE_CACHE = 5  # Current +- 2 pages


class PDFStudioError(Exception):
    """User-friendly error raised on PDF I/O or corruption issues."""


def compute_file_hash(file_path: str) -> str:
    """Compute SHA-256 hash of a file in chunks."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def apply_reading_mode(
    img: Image.Image,
    mode: str,
    photo_boxes_px: Optional[List[Tuple[int, int, int, int]]] = None,
) -> Image.Image:
    """Post-process rendered RGB PIL page image for dark, sepia, or light mode."""
    if mode == "light":
        return img

    if mode == "dark":
        orig_arr = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0
        r, g, b = orig_arr[..., 0], orig_arr[..., 1], orig_arr[..., 2]

        cmax = np.maximum(np.maximum(r, g), b)
        cmin = np.minimum(np.minimum(r, g), b)
        L = 0.5 * (cmax + cmin)

        # If the PDF page itself is already dark-themed (e.g. dark slides), keep it dark
        L_sub = L[::4, ::4]
        if float(np.median(L_sub)) < 0.38:
            dimmed = np.clip(orig_arr * 0.90 + (12.0 / 255.0) * 0.10, 0.0, 1.0)
            return Image.fromarray((dimmed * 255.0).astype(np.uint8), mode="RGB")

        # Adaptive paper white-point normalization (handles off-white / scanned pages)
        p95 = float(np.percentile(L_sub, 95))
        if 0.72 < p95 < 0.995:
            rgb = np.clip(orig_arr * (1.0 / p95), 0.0, 1.0)
            r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
            cmax = np.maximum(np.maximum(r, g), b)
            cmin = np.minimum(np.minimum(r, g), b)
            L = 0.5 * (cmax + cmin)
        else:
            rgb = orig_arr

        delta = cmax - cmin

        # Invert HSL lightness while preserving exact hue (blue stays blue, red stays red)
        L_inv = np.clip((1.0 - L - 0.03) / 0.97, 0.0, 1.0)
        np.power(L_inv, 0.78, out=L_inv)

        eps = 1e-6
        denom_old = np.where(L <= 0.5, 2.0 * L, 2.0 * (1.0 - L))
        S = np.where(delta > eps, delta / np.maximum(denom_old, eps), 0.0)
        S = np.clip(S * 0.90, 0.0, 1.0)

        denom_new = np.where(L_inv <= 0.5, 2.0 * L_inv, 2.0 * (1.0 - L_inv))
        new_delta = S * denom_new
        ratio = np.where(delta > eps, new_delta / np.maximum(delta, eps), 0.0)

        nr = np.clip(L_inv + (r - L) * ratio, 0.0, 1.0)
        ng = np.clip(L_inv + (g - L) * ratio, 0.0, 1.0)
        nb = np.clip(L_inv + (b - L) * ratio, 0.0, 1.0)

        # Map [0..1] onto soothing #1e1e2e paper and crisp glare-free #e8eaf2 ink
        bg = np.array([30.0 / 255.0, 30.0 / 255.0, 46.0 / 255.0], dtype=np.float32)
        fg = np.array([232.0 / 255.0, 234.0 / 255.0, 242.0 / 255.0], dtype=np.float32)
        out = bg + np.stack([nr, ng, nb], axis=-1) * (fg - bg)

        # Preserve natural colors of embedded photographs (non-white-background figures)
        if photo_boxes_px:
            h_img, w_img = out.shape[:2]
            for x0, y0, x1, y1 in photo_boxes_px:
                x0c, y0c = max(0, x0), max(0, y0)
                x1c, y1c = min(w_img, x1), min(h_img, y1)
                if x1c - x0c < 16 or y1c - y0c < 16:
                    continue
                crop_l = L[y0c:y1c, x0c:x1c]
                white_frac = float(np.mean(crop_l > 0.88))
                if white_frac < 0.35:
                    out[y0c:y1c, x0c:x1c] = np.clip(orig_arr[y0c:y1c, x0c:x1c] * 0.88, 0.0, 1.0)

        return Image.fromarray(np.clip(out * 255.0, 0, 255).astype(np.uint8), mode="RGB")

    if mode == "sepia":
        # Warm #f4ecd8 (244, 236, 216) paper tone
        arr = np.asarray(img.convert("RGB"), dtype=np.float32)
        tint = np.array([244.0 / 255.0, 236.0 / 255.0, 216.0 / 255.0], dtype=np.float32)
        out = arr * tint
        return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), mode="RGB")

    return img


class PDFDocumentWrapper:
    """Thread-safe wrapper around a PyMuPDF document with annotations, cache, and undo/redo."""

    def __init__(self, file_path: str) -> None:
        if not os.path.exists(file_path):
            raise PDFStudioError(f"File not found: {file_path}")
        if not os.access(file_path, os.R_OK):
            raise PDFStudioError(
                f"Permission denied reading '{file_path}'. Check file permissions."
            )

        self.file_path: str = os.path.abspath(file_path)
        self.file_name: str = os.path.basename(self.file_path)
        self._lock = threading.RLock()
        self.annotations = AnnotationManager()
        self._cache: OrderedDict[Tuple[int, int, str], Image.Image] = OrderedDict()
        self._undo_stack: List[Dict[str, Any]] = []
        self._redo_stack: List[Dict[str, Any]] = []
        self._page_ops_modified: bool = False

        try:
            self._doc: pymupdf.Document = pymupdf.open(self.file_path)
            if self._doc.is_encrypted and not self._doc.authenticate(""):
                raise PDFStudioError(
                    "This PDF is password-encrypted. Please unlock it before opening."
                )
            if self._doc.page_count == 0:
                raise PDFStudioError("The PDF file contains zero pages or is corrupted.")
        except PDFStudioError:
            raise
        except PermissionError as exc:
            raise PDFStudioError(
                f"Cannot access '{self.file_name}': {exc}. Try running with read permissions."
            ) from exc
        except Exception as exc:
            logger.exception("Failed to open PDF: %s", file_path)
            raise PDFStudioError(
                f"Unable to open '{self.file_name}'. The file may be corrupted or not a valid PDF.\n({exc})"
            ) from exc

        try:
            self.file_hash: str = compute_file_hash(self.file_path)
        except Exception:
            self.file_hash = hashlib.sha256(self.file_path.encode("utf-8")).hexdigest()

        self._load_embedded_annotations()
        self.push_undo_state(initial=True)

    @property
    def page_count(self) -> int:
        with self._lock:
            return self._doc.page_count

    @property
    def is_dirty(self) -> bool:
        return self.annotations.dirty or self._page_ops_modified

    def close(self) -> None:
        with self._lock:
            self._cache.clear()
            try:
                self._doc.close()
            except Exception:
                pass

    def invalidate_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def invalidate_page_cache(self, page_num: int) -> None:
        with self._lock:
            keys = [k for k in self._cache if k[0] == page_num]
            for k in keys:
                self._cache.pop(k, None)

    def _load_embedded_annotations(self) -> None:
        with self._lock:
            try:
                names = self._doc.embfile_names()
                if EMBEDDED_ANNOT_NAME in names:
                    raw = self._doc.embfile_get(EMBEDDED_ANNOT_NAME)
                    items = json.loads(raw.decode("utf-8"))
                    if isinstance(items, list):
                        self.annotations.load_json_list(items)
            except Exception as exc:
                logger.warning("Could not parse embedded annotations: %s", exc)

    # ------------------------------------------------------------------
    # Undo / Redo (annotations + structural page edits)
    # ------------------------------------------------------------------
    def push_undo_state(self, include_pdf_bytes: bool = False, initial: bool = False) -> None:
        with self._lock:
            state: Dict[str, Any] = {
                "annots": self.annotations.snapshot(),
                "page_ops_modified": self._page_ops_modified,
                "pdf_bytes": self._doc.tobytes() if include_pdf_bytes else None,
            }
            if initial:
                self._undo_stack = [state]
                self._redo_stack.clear()
            else:
                self._undo_stack.append(state)
                if len(self._undo_stack) > 51:
                    self._undo_stack.pop(0)
                self._redo_stack.clear()

    def can_undo(self) -> bool:
        return len(self._undo_stack) > 1

    def can_redo(self) -> bool:
        return len(self._redo_stack) > 0

    def undo(self) -> bool:
        with self._lock:
            if not self.can_undo():
                return False
            current_has_bytes = self._undo_stack[-1].get("pdf_bytes") is not None
            current_state: Dict[str, Any] = {
                "annots": self.annotations.snapshot(),
                "page_ops_modified": self._page_ops_modified,
                "pdf_bytes": self._doc.tobytes() if current_has_bytes else None,
            }
            popped = self._undo_stack.pop()
            if popped.get("pdf_bytes") is not None and current_state["pdf_bytes"] is None:
                current_state["pdf_bytes"] = self._doc.tobytes()
            self._redo_stack.append(current_state)
            target = self._undo_stack[-1]
            self._apply_state(target, popped.get("pdf_bytes"))
            return True

    def redo(self) -> bool:
        with self._lock:
            if not self.can_redo():
                return False
            target = self._redo_stack.pop()
            save_bytes = target.get("pdf_bytes") is not None
            self._undo_stack.append(
                {
                    "annots": self.annotations.snapshot(),
                    "page_ops_modified": self._page_ops_modified,
                    "pdf_bytes": self._doc.tobytes() if save_bytes else None,
                }
            )
            self._apply_state(target, target.get("pdf_bytes"))
            return True

    def _apply_state(self, state: Dict[str, Any], fallback_pdf_bytes: Optional[bytes]) -> None:
        pdf_bytes = state.get("pdf_bytes") or fallback_pdf_bytes
        if pdf_bytes is not None:
            new_doc = pymupdf.open("pdf", pdf_bytes)
            self._doc.close()
            self._doc = new_doc
            self._cache.clear()
        self.annotations.restore(state["annots"])
        self._page_ops_modified = bool(state.get("page_ops_modified", False))

    # ------------------------------------------------------------------
    # Rendering & Cache
    # ------------------------------------------------------------------
    def get_page_size(self, page_num: int) -> Tuple[float, float]:
        with self._lock:
            if not (0 <= page_num < self._doc.page_count):
                return (612.0, 792.0)
            rect = self._doc[page_num].rect
            return (float(rect.width), float(rect.height))

    def render_page(
        self, page_num: int, zoom: float = 1.0, reading_mode: str = "dark"
    ) -> Image.Image:
        """Render page to RGB PIL Image with 5-page LRU cache."""
        zoom_pct = int(round(zoom * 100))
        key = (page_num, zoom_pct, reading_mode)

        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]

            if not (0 <= page_num < self._doc.page_count):
                raise PDFStudioError(f"Page {page_num + 1} out of range.")

            page = self._doc[page_num]
            mat = pymupdf.Matrix(zoom, zoom)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            photo_boxes_px: Optional[List[Tuple[int, int, int, int]]] = None
            if reading_mode == "dark":
                page_area = max(1.0, float(page.rect.width * page.rect.height))
                boxes: List[Tuple[int, int, int, int]] = []
                for info in page.get_image_info(xrefs=False):
                    bbox = info.get("bbox")
                    if not bbox:
                        continue
                    bx0, by0, bx1, by1 = bbox
                    area_frac = abs((bx1 - bx0) * (by1 - by0)) / page_area
                    if 0.002 < area_frac < 0.70:
                        boxes.append(
                            (
                                int(round(bx0 * zoom)),
                                int(round(by0 * zoom)),
                                int(round(bx1 * zoom)),
                                int(round(by1 * zoom)),
                            )
                        )
                if boxes:
                    photo_boxes_px = boxes
            processed = apply_reading_mode(img, reading_mode, photo_boxes_px=photo_boxes_px)

            self._cache[key] = processed
            self._cache.move_to_end(key)
            while len(self._cache) > MAX_PAGE_CACHE:
                self._cache.popitem(last=False)
            return processed

    def render_thumbnail(self, page_num: int, max_width: int = 136) -> Image.Image:
        """Render a lightweight thumbnail PIL Image for the sidebar."""
        with self._lock:
            if not (0 <= page_num < self._doc.page_count):
                raise PDFStudioError(f"Page {page_num + 1} out of range.")
            page = self._doc[page_num]
            scale = max(0.1, min(0.6, max_width / max(1.0, page.rect.width)))
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    # ------------------------------------------------------------------
    # Text extraction & search
    # ------------------------------------------------------------------
    def get_page_text(self, page_num: int) -> str:
        with self._lock:
            if not (0 <= page_num < self._doc.page_count):
                return ""
            return self._doc[page_num].get_text("text")

    def get_word_boxes(self, page_num: int) -> List[Tuple[float, float, float, float, str]]:
        """Return list of (x0, y0, x1, y1, word) in PDF points."""
        with self._lock:
            if not (0 <= page_num < self._doc.page_count):
                return []
            words = self._doc[page_num].get_text("words")
            return [(float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4])) for w in words]

    def get_text_in_rect(self, page_num: int, rect: Tuple[float, float, float, float]) -> str:
        with self._lock:
            if not (0 <= page_num < self._doc.page_count):
                return ""
            x0, y0, x1, y1 = rect
            r = pymupdf.Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
            return self._doc[page_num].get_text("text", clip=r).strip()

    def search_text(self, query: str) -> List[Tuple[int, Tuple[float, float, float, float]]]:
        """Search all pages for query, returning [(page_num, (x0, y0, x1, y1)), ...]."""
        q = query.strip()
        if not q:
            return []
        matches: List[Tuple[int, Tuple[float, float, float, float]]] = []
        with self._lock:
            for pno in range(self._doc.page_count):
                rects = self._doc[pno].search_for(q)
                for r in rects:
                    matches.append((pno, (float(r.x0), float(r.y0), float(r.x1), float(r.y1))))
        return matches

    def search_phrase_rects(
        self, page_num: int, phrase: str
    ) -> List[Tuple[float, float, float, float]]:
        """Locate bounding boxes of a phrase/sentence on a single page."""
        p = " ".join(phrase.split())
        if not p:
            return []
        with self._lock:
            if not (0 <= page_num < self._doc.page_count):
                return []
            rects = self._doc[page_num].search_for(p[:180])
            return [(float(r.x0), float(r.y0), float(r.x1), float(r.y1)) for r in rects]

    # ------------------------------------------------------------------
    # Structural page operations (Delete, Reorder, Duplicate)
    # ------------------------------------------------------------------
    def delete_pages(self, page_indices: List[int]) -> None:
        with self._lock:
            unique = sorted(set(i for i in page_indices if 0 <= i < self._doc.page_count))
            if not unique:
                return
            if len(unique) >= self._doc.page_count:
                raise PDFStudioError("Cannot delete all pages from the document.")

            # Save snapshot with PDF bytes BEFORE mutating so undo restores pages
            self._undo_stack[-1]["pdf_bytes"] = self._doc.tobytes()
            for idx in reversed(unique):
                self._doc.delete_page(idx)
            self.annotations.on_pages_deleted(set(unique))
            self._page_ops_modified = True
            self._cache.clear()
            self.push_undo_state(include_pdf_bytes=True)

    def reorder_pages(self, new_order: List[int]) -> None:
        with self._lock:
            if len(new_order) != self._doc.page_count or sorted(new_order) != list(
                range(self._doc.page_count)
            ):
                raise PDFStudioError("Invalid page reorder sequence.")
            if new_order == list(range(self._doc.page_count)):
                return

            self._undo_stack[-1]["pdf_bytes"] = self._doc.tobytes()
            self._doc.select(new_order)
            self.annotations.on_pages_reordered(new_order)
            self._page_ops_modified = True
            self._cache.clear()
            self.push_undo_state(include_pdf_bytes=True)

    def duplicate_page(self, page_index: int) -> None:
        with self._lock:
            if not (0 <= page_index < self._doc.page_count):
                return
            self._undo_stack[-1]["pdf_bytes"] = self._doc.tobytes()
            self._doc.fullcopy_page(page_index, to=page_index + 1)
            # Shift annotations on pages after page_index
            new_order = list(range(page_index + 1)) + [page_index] + list(
                range(page_index + 1, self._doc.page_count - 1)
            )
            _ = new_order  # Shift only annotations after page_index
            shifted: Dict[int, List[Any]] = {}
            for pno, annots in self.annotations._pages.items():
                target_pno = pno + 1 if pno > page_index else pno
                for a in annots:
                    a.page = target_pno
                shifted[target_pno] = annots
            self.annotations._pages = shifted
            self.annotations.dirty = True
            self._page_ops_modified = True
            self._cache.clear()
            self.push_undo_state(include_pdf_bytes=True)

    # ------------------------------------------------------------------
    # Save with embedded + native PDF annotations & backup
    # ------------------------------------------------------------------
    def save(self, output_path: Optional[str] = None, create_backup: bool = True) -> str:
        """Write document + all annotations to output_path (or current file_path)."""
        target = os.path.abspath(output_path or self.file_path)

        with self._lock:
            # Build clean working copy in memory so active document stays untouched
            out_doc = pymupdf.open("pdf", self._doc.tobytes())
            try:
                self._strip_previous_studio_annots(out_doc)
                self._apply_annotations_to_doc(out_doc)

                # Store rich JSON payload as embedded file for round-trip editing
                payload = json.dumps(self.annotations.to_json_list()).encode("utf-8")
                if EMBEDDED_ANNOT_NAME in out_doc.embfile_names():
                    out_doc.embfile_del(EMBEDDED_ANNOT_NAME)
                out_doc.embfile_add(EMBEDDED_ANNOT_NAME, buffer_=payload, desc="PDF Studio Annotations")

                if create_backup and os.path.exists(target):
                    bak_path = target + ".bak"
                    try:
                        shutil.copy2(target, bak_path)
                    except Exception as exc:
                        logger.warning("Backup creation failed: %s", exc)

                target_dir = os.path.dirname(target) or "."
                os.makedirs(target_dir, exist_ok=True)
                fd, tmp_path = tempfile.mkstemp(suffix=".pdf", dir=target_dir)
                os.close(fd)
                try:
                    out_doc.save(tmp_path, garbage=4, deflate=True)
                    out_doc.close()
                    # Verify temp file is a valid readable PDF before replacing original
                    verify_doc = pymupdf.open(tmp_path)
                    try:
                        if verify_doc.page_count <= 0:
                            raise PDFStudioError("Saved PDF verification failed: 0 pages.")
                    finally:
                        verify_doc.close()

                    if target == self.file_path:
                        self._doc.close()
                    try:
                        os.replace(tmp_path, target)
                    finally:
                        if target == self.file_path and self._doc.is_closed:
                            self._doc = pymupdf.open(target)
                except Exception:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                    raise
            finally:
                try:
                    if not out_doc.is_closed:
                        out_doc.close()
                except Exception:
                    pass

            self.file_path = target
            self.file_name = os.path.basename(target)
            self.file_hash = compute_file_hash(target)
            self.annotations.dirty = False
            self._page_ops_modified = False
            return target

    @staticmethod
    def _strip_previous_studio_annots(doc: pymupdf.Document) -> None:
        for page in doc:
            to_delete = []
            for annot in page.annots() or []:
                info = annot.info or {}
                if info.get("subject") == "PDFStudio":
                    to_delete.append(annot)
            for annot in to_delete:
                page.delete_annot(annot)

    def _apply_annotations_to_doc(self, doc: pymupdf.Document) -> None:
        font_map = {
            "Inter": "helv",
            "Arial": "helv",
            "Times New Roman": "times",
            "Courier New": "cour",
            "Verdana": "helv",
        }
        for page_num in range(doc.page_count):
            page = doc[page_num]
            annots = self.annotations.get_page_annotations(page_num)
            for item in annots:
                try:
                    if isinstance(item, HighlightAnnot):
                        rgb = hex_to_rgb_float(item.color)
                        for r in item.rects:
                            rect = pymupdf.Rect(min(r[0], r[2]), min(r[1], r[3]), max(r[0], r[2]), max(r[1], r[3]))
                            if rect.width > 1 and rect.height > 1:
                                a = page.add_highlight_annot(rect)
                                a.set_colors(stroke=rgb)
                                a.set_opacity(item.opacity)
                                a.set_info(subject="PDFStudio")
                                a.update()

                    elif isinstance(item, PenStrokeAnnot):
                        if len(item.points) >= 2:
                            smoothed = smooth_bezier_points(item.points, steps_per_segment=4)
                            rgb = hex_to_rgb_float(item.color)
                            a = page.add_ink_annot([[(p[0], p[1]) for p in smoothed]])
                            a.set_colors(stroke=rgb)
                            a.set_border(width=item.width)
                            a.set_info(subject="PDFStudio")
                            a.update()

                    elif isinstance(item, TextBoxAnnot):
                        if item.text.strip():
                            rect = pymupdf.Rect(
                                item.x,
                                item.y,
                                item.x + max(40.0, item.width),
                                item.y + max(20.0, item.height),
                            )
                            rgb = hex_to_rgb_float(item.color)
                            fname = font_map.get(item.font_family, "helv")
                            a = page.add_freetext_annot(
                                rect,
                                item.text,
                                fontsize=item.font_size,
                                fontname=fname,
                                text_color=rgb,
                            )
                            a.set_info(subject="PDFStudio")
                            a.update()

                    elif isinstance(item, ImageAnnot):
                        rect = pymupdf.Rect(
                            item.x,
                            item.y,
                            item.x + max(10.0, item.width),
                            item.y + max(10.0, item.height),
                        )
                        page.insert_image(rect, stream=item.image_bytes)

                    elif isinstance(item, StickyNoteAnnot):
                        a = page.add_text_annot((item.x, item.y), item.text or "Note", icon="Note")
                        a.set_colors(stroke=hex_to_rgb_float("#FBC02D"))
                        a.set_info(subject="PDFStudio", title="Sticky Note")
                        a.update()

                    elif isinstance(item, ShapeAnnot):
                        stroke = hex_to_rgb_float(item.border_color)
                        fill = hex_to_rgb_float(item.fill_color) if item.fill_color else None
                        rect = pymupdf.Rect(
                            min(item.x0, item.x1),
                            min(item.y0, item.y1),
                            max(item.x0, item.x1),
                            max(item.y0, item.y1),
                        )
                        if item.shape_type == "rect":
                            a = page.add_rect_annot(rect)
                            a.set_colors(stroke=stroke, fill=fill)
                            a.set_border(width=item.stroke_width)
                            if fill:
                                a.set_opacity(item.fill_opacity)
                            a.set_info(subject="PDFStudio")
                            a.update()
                        elif item.shape_type == "ellipse":
                            a = page.add_circle_annot(rect)
                            a.set_colors(stroke=stroke, fill=fill)
                            a.set_border(width=item.stroke_width)
                            if fill:
                                a.set_opacity(item.fill_opacity)
                            a.set_info(subject="PDFStudio")
                            a.update()
                        elif item.shape_type in ("line", "arrow"):
                            a = page.add_line_annot(
                                pymupdf.Point(item.x0, item.y0),
                                pymupdf.Point(item.x1, item.y1),
                            )
                            a.set_colors(stroke=stroke)
                            a.set_border(width=item.stroke_width)
                            if item.shape_type == "arrow":
                                a.set_line_ends(
                                    pymupdf.PDF_ANNOT_LE_NONE,
                                    pymupdf.PDF_ANNOT_LE_OPEN_ARROW,
                                )
                            a.set_info(subject="PDFStudio")
                            a.update()
                except Exception as exc:
                    logger.warning("Failed embedding annotation %s: %s", item.id, exc)
