"""PyMuPDF-backed PDF engine with LRU page cache, Pillow reading modes, and undo/redo."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import shutil
import tempfile
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pymupdf
from PIL import Image

from core.annotations import (
    MAX_PAYLOAD_BYTES,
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
MAX_PAGE_CACHE = 12  # keeps pages already scrolled past, no re-render when scrolling back
MAX_DRAFT_CACHE = 150
MAX_OPEN_PDF_BYTES = 500 * 1024 * 1024  # 500 MB


class PDFStudioError(Exception):
    """User-friendly error raised on PDF I/O or corruption issues."""

    def __init__(self, message: str = "", recovery_path: Optional[str] = None) -> None:
        super().__init__(message)
        self.recovery_path = recovery_path


class DocumentClosedError(PDFStudioError):
    """Raised when accessing a closed PDFDocumentWrapper."""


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
                    crop_delta = delta[y0c:y1c, x0c:x1c]
                    neutral_white = (
                        np.clip((crop_l - 0.78) / 0.14, 0.0, 1.0)
                        * np.clip(1.0 - crop_delta / 0.15, 0.0, 1.0)
                    )[..., np.newaxis]
                    photo_rgb = np.clip(orig_arr[y0c:y1c, x0c:x1c] * 0.88, 0.0, 1.0)
                    out[y0c:y1c, x0c:x1c] = (
                        out[y0c:y1c, x0c:x1c] * neutral_white
                        + photo_rgb * (1.0 - neutral_white)
                    )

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
        self._closed: bool = False
        self.annotations = AnnotationManager()
        self._rejected_annotations: List[Dict[str, Any]] = []
        self._annotation_load_status: str = "none"
        self._cache: OrderedDict[Tuple[int, float, str], Image.Image] = OrderedDict()
        self._draft_cache: OrderedDict[Tuple[int, str], Image.Image] = OrderedDict()
        self._page_size_cache: Dict[int, Tuple[float, float]] = {}
        self._displaylist_cache: OrderedDict[int, Any] = OrderedDict()
        self._generation: int = 0
        self._undo_stack: List[Dict[str, Any]] = []
        self._redo_stack: List[Dict[str, Any]] = []
        self._page_ops_modified: bool = False

        self._doc: Optional[pymupdf.Document] = None
        try:
            if os.path.getsize(self.file_path) > MAX_OPEN_PDF_BYTES:
                raise PDFStudioError(
                    f"This PDF is larger than the {MAX_OPEN_PDF_BYTES // (1024*1024)} MB safety limit and cannot be opened."
                )
            self._doc = pymupdf.open(self.file_path)
            if self._doc.is_encrypted and not self._doc.authenticate(""):
                raise PDFStudioError(
                    "This PDF is password-encrypted. Please unlock it before opening."
                )
            if self._doc.page_count == 0:
                raise PDFStudioError("The PDF file contains zero pages or is corrupted.")
            if self._doc.page_count > 20000:
                raise PDFStudioError("This PDF has too many pages to open safely.")
            self.file_hash: str = compute_file_hash(self.file_path)
            self._load_embedded_annotations()
            if self._annotation_load_status in ("valid", "partial"):
                self._strip_studio_from_live_doc()
        except PDFStudioError:
            if self._doc is not None and not self._doc.is_closed:
                self._doc.close()
            raise
        except PermissionError as exc:
            if self._doc is not None and not self._doc.is_closed:
                self._doc.close()
            raise PDFStudioError(
                f"Cannot access '{self.file_name}': {exc}. Try running with read permissions."
            ) from exc
        except Exception as exc:
            if self._doc is not None and not self._doc.is_closed:
                self._doc.close()
            logger.exception("Failed to open PDF: %s", file_path)
            raise PDFStudioError(
                f"Unable to open '{self.file_name}'. The file may be corrupted or not a valid PDF.\n({exc})"
            ) from exc

        self.push_undo_state(initial=True)

    @property
    def is_closed(self) -> bool:
        with self._lock:
            return self._closed or self._doc is None or self._doc.is_closed

    def _ensure_open(self) -> None:
        if self._closed or self._doc is None or self._doc.is_closed:
            raise DocumentClosedError("Document is closed.")

    @property
    def page_count(self) -> int:
        with self._lock:
            self._ensure_open()
            return self._doc.page_count

    @property
    def is_dirty(self) -> bool:
        return self.annotations.dirty or self._page_ops_modified

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._clear_caches()
            if self._doc is not None:
                try:
                    if not self._doc.is_closed:
                        self._doc.close()
                except Exception:
                    pass

    def _clear_caches(self) -> None:
        self._cache.clear()
        self._draft_cache.clear()
        self._page_size_cache.clear()
        self._displaylist_cache.clear()
        self._generation += 1

    def invalidate_cache(self) -> None:
        with self._lock:
            self._clear_caches()

    def invalidate_page_cache(self, page_num: int) -> None:
        with self._lock:
            keys = [k for k in self._cache if k[0] == page_num]
            for k in keys:
                self._cache.pop(k, None)

    def _load_embedded_annotations(self) -> None:
        with self._lock:
            self._ensure_open()
            try:
                names = self._doc.embfile_names()
                if EMBEDDED_ANNOT_NAME not in names:
                    self._annotation_load_status = "missing"
                    return
                try:
                    info = self._doc.embfile_info(EMBEDDED_ANNOT_NAME) or {}
                    rep_len = info.get("length")
                    if rep_len is None:
                        rep_len = info.get("size")
                    if isinstance(rep_len, int) and rep_len > MAX_PAYLOAD_BYTES:
                        raise ValueError(
                            f"Embedded annotation payload exceeds {MAX_PAYLOAD_BYTES} bytes."
                        )
                except ValueError:
                    raise
                except Exception:
                    pass
                raw = self._doc.embfile_get(EMBEDDED_ANNOT_NAME)
                if len(raw) > MAX_PAYLOAD_BYTES:
                    raise ValueError(f"Embedded annotation payload exceeds {MAX_PAYLOAD_BYTES} bytes.")

                def _reject_const(c: str) -> None:
                    raise ValueError(f"Invalid JSON constant: {c}")

                items = json.loads(raw.decode("utf-8"), parse_constant=_reject_const)
                if not isinstance(items, list):
                    raise ValueError("Embedded annotation payload is not a JSON list.")
                res = self.annotations.load_json_list(items)
                self._rejected_annotations = list(res.get("rejected_records", []))
                if res["rejected"] > 0:
                    self._annotation_load_status = "partial"
                    logger.warning(
                        "Loaded %d annotations with %d corrupted record(s) retained for recovery.",
                        res["loaded"],
                        res["rejected"],
                    )
                else:
                    self._annotation_load_status = "valid"
            except Exception as exc:
                self._annotation_load_status = "corrupted"
                self.annotations.dirty = True
                logger.error("Could not parse embedded annotations: %s", exc)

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
            self._clear_caches()
        self.annotations.restore(state["annots"])
        self._page_ops_modified = bool(state.get("page_ops_modified", False))

    # ------------------------------------------------------------------
    # Rendering & Cache
    # ------------------------------------------------------------------
    def get_page_size(self, page_num: int) -> Tuple[float, float]:
        with self._lock:
            self._ensure_open()
            if not (0 <= page_num < self._doc.page_count):
                raise PDFStudioError(f"Page {page_num + 1} out of range.")
            cached = self._page_size_cache.get(page_num)
            if cached is not None:
                return cached
            rect = self._doc[page_num].rect
            size = (float(rect.width), float(rect.height))
            self._page_size_cache[page_num] = size
            return size

    def render_page(
        self, page_num: int, zoom: float = 1.0, reading_mode: str = "dark"
    ) -> Image.Image:
        """Render page to RGB PIL Image with 5-page LRU cache and safety limits."""
        if not isinstance(zoom, (int, float)) or not math.isfinite(zoom) or zoom <= 0:
            raise PDFStudioError(f"Invalid zoom value: {zoom!r}")
        safe_zoom = round(max(0.25, min(4.0, float(zoom))), 4)

        with self._lock:
            self._ensure_open()
            if not (0 <= page_num < self._doc.page_count):
                raise PDFStudioError(f"Page {page_num + 1} out of range.")

            page = self._doc[page_num]
            est_pixels = (page.rect.width * safe_zoom) * (page.rect.height * safe_zoom)
            max_pixels = 25_000_000.0
            eff_zoom = safe_zoom
            if est_pixels > max_pixels:
                eff_zoom = round(safe_zoom * ((max_pixels / est_pixels) ** 0.5), 4)
                logger.warning(
                    "Capping render zoom on page %s from %.2f to %.4f to stay within pixel limit.",
                    page_num + 1,
                    safe_zoom,
                    eff_zoom,
                )

            key = (page_num, eff_zoom, reading_mode)
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            gen = self._generation

            mat = pymupdf.Matrix(eff_zoom, eff_zoom)
            dl = self._displaylist_cache.get(page_num)
            if dl is None:
                dl = page.get_displaylist()
                self._displaylist_cache[page_num] = dl
            self._displaylist_cache.move_to_end(page_num)
            while len(self._displaylist_cache) > 20:
                self._displaylist_cache.popitem(last=False)
            pix = dl.get_pixmap(matrix=mat, colorspace=pymupdf.csRGB, alpha=False)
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
                                int(round(bx0 * eff_zoom)),
                                int(round(by0 * eff_zoom)),
                                int(round(bx1 * eff_zoom)),
                                int(round(by1 * eff_zoom)),
                            )
                        )
                if boxes:
                    photo_boxes_px = boxes

        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        processed = apply_reading_mode(img, reading_mode, photo_boxes_px=photo_boxes_px)

        with self._lock:
            if gen == self._generation:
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

    def render_draft(self, page_num: int, reading_mode: str = "dark", max_w: int = 300) -> Image.Image:
        """Tiny, fast low-res page image used as an instant placeholder while the sharp page renders."""
        key = (page_num, reading_mode)
        with self._lock:
            self._ensure_open()
            cached = self._draft_cache.get(key)
            if cached is not None:
                self._draft_cache.move_to_end(key)
                return cached
            if not (0 <= page_num < self._doc.page_count):
                raise PDFStudioError(f"Page {page_num + 1} out of range.")
            gen = self._generation
            page = self._doc[page_num]
            scale = max(0.05, min(1.0, max_w / max(1.0, page.rect.width)))
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        out = apply_reading_mode(img, reading_mode)   # no photo_boxes: cheap on a small image
        with self._lock:
            if gen == self._generation:
                self._draft_cache[key] = out
                self._draft_cache.move_to_end(key)
                while len(self._draft_cache) > MAX_DRAFT_CACHE:
                    self._draft_cache.popitem(last=False)
        return out

    def get_cached_draft(self, page_num: int, reading_mode: str) -> Optional[Image.Image]:
        """Non-blocking lookup (NO lock on purpose - called from the Tk main thread)."""
        return self._draft_cache.get((page_num, reading_mode))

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
            self._clear_caches()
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
            self._clear_caches()
            self.push_undo_state(include_pdf_bytes=True)

    def duplicate_page(self, page_index: int) -> None:
        with self._lock:
            if not (0 <= page_index < self._doc.page_count):
                return
            self._undo_stack[-1]["pdf_bytes"] = self._doc.tobytes()
            self._doc.fullcopy_page(page_index, to=page_index + 1)
            self.annotations.on_pages_duplicated(page_index)
            self._page_ops_modified = True
            self._clear_caches()
            self.push_undo_state(include_pdf_bytes=True)

    # ------------------------------------------------------------------
    # Save with embedded + native PDF annotations & backup
    # ------------------------------------------------------------------
    def save(
        self,
        output_path: Optional[str] = None,
        create_backup: bool = False,
        keep_recovery: bool = True,
    ) -> str:
        """Write document + all annotations to output_path (or current file_path)."""
        target = os.path.abspath(output_path or self.file_path)

        with self._lock:
            # Build clean working copy in memory so active document stays untouched
            out_doc = pymupdf.open("pdf", self._doc.tobytes())
            try:
                prev_baked = self._strip_previous_studio_annots(out_doc)
                self._apply_annotations_to_doc(out_doc, prev_baked=prev_baked)

                # Store rich JSON payload as embedded file for round-trip editing
                payload = json.dumps(self.annotations.to_json_list()).encode("utf-8")
                if EMBEDDED_ANNOT_NAME in out_doc.embfile_names():
                    out_doc.embfile_del(EMBEDDED_ANNOT_NAME)
                out_doc.embfile_add(EMBEDDED_ANNOT_NAME, buffer_=payload, desc="PDF Studio Annotations")

                target_dir = os.path.dirname(target) or "."
                os.makedirs(target_dir, exist_ok=True)
                fd, tmp_path = tempfile.mkstemp(suffix=".pdf", dir=target_dir)
                os.close(fd)
                tmp_verified = False
                retain_tmp = False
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
                    tmp_verified = True

                    live_bytes: Optional[bytes] = None
                    if target == self.file_path:
                        live_bytes = self._doc.tobytes()
                        self._doc.close()
                    replaced, last_exc = False, None
                    try:
                        for attempt in range(8):
                            try:
                                os.replace(tmp_path, target)
                                replaced = True
                                break
                            except PermissionError as exc:
                                last_exc = exc
                                time.sleep(0.08 * (attempt + 1))
                        if not replaced:
                            try:
                                shutil.copyfile(tmp_path, target)
                                replaced = True
                                if os.path.exists(tmp_path):
                                    os.remove(tmp_path)
                            except OSError as exc:
                                last_exc = exc
                        if replaced and os.path.exists(target):
                            try:
                                shutil.copymode(target, target)
                            except Exception:
                                pass
                    finally:
                        if target == self.file_path and self._doc.is_closed:
                            if replaced:
                                self._doc = pymupdf.open(target)
                            else:
                                self._doc = pymupdf.open("pdf", live_bytes)
                            self._strip_studio_from_live_doc()
                    if not replaced:
                        if tmp_verified and keep_recovery and os.path.exists(tmp_path):
                            stem, _ext = os.path.splitext(target)
                            rec_path = tmp_path
                            for idx in range(1, 1000):
                                suffix = ".recovered.pdf" if idx == 1 else f".recovered-{idx}.pdf"
                                candidate = stem + suffix
                                if not os.path.exists(candidate):
                                    try:
                                        os.replace(tmp_path, candidate)
                                        rec_path = candidate
                                    except OSError:
                                        rec_path = tmp_path
                                    break
                            retain_tmp = True
                            raise PDFStudioError(
                                f"Could not replace '{os.path.basename(target)}': {last_exc}. "
                                f"Your edits were saved to a recovery copy: {rec_path}",
                                recovery_path=rec_path,
                            ) from last_exc
                        raise PDFStudioError(
                            f"Could not replace '{os.path.basename(target)}': {last_exc}."
                        ) from last_exc

                    if target != self.file_path:
                        new_doc = pymupdf.open(target)
                        old_doc = self._doc
                        self._doc = new_doc
                        self._strip_studio_from_live_doc()
                        try:
                            if old_doc is not None and not old_doc.is_closed:
                                old_doc.close()
                        except Exception:
                            pass
                except Exception:
                    if not retain_tmp and os.path.exists(tmp_path):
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
            self._clear_caches()
            try:
                self.file_hash = compute_file_hash(target)
            except Exception as exc:
                logger.warning("Post-save hash calculation failed for '%s': %s", target, exc)
            self.annotations.dirty = False
            self._page_ops_modified = False
            return target

    @staticmethod
    def _is_valid_baked_entry(entry: Any, page_count: int) -> bool:
        if not isinstance(entry, dict):
            return False
        xref = entry.get("xref")
        geom = entry.get("geom")
        if not isinstance(xref, int) or xref <= 0:
            return False
        if not isinstance(geom, list) or len(geom) != 5:
            return False
        pno = geom[0]
        if not isinstance(pno, int) or not (0 <= pno < page_count):
            return False
        return all(isinstance(v, (int, float)) and math.isfinite(v) for v in geom[1:])

    def _strip_studio_from_live_doc(self) -> None:
        """Remove PDFStudio annotations (and legacy baked images) from the in-memory doc only. The annotation model owns them on screen."""
        with self._lock:
            if self._doc is None or self._doc.is_closed:
                return
            for page in self._doc:
                to_delete = []
                for annot in page.annots() or []:
                    info = annot.info or {}
                    if info.get("subject") == "PDFStudio":
                        to_delete.append(annot)
                for annot in to_delete:
                    page.delete_annot(annot)
            baked_name = "pdf_studio_baked_images.json"
            if baked_name in self._doc.embfile_names():
                try:
                    data = json.loads(self._doc.embfile_get(baked_name).decode("utf-8"))
                    if isinstance(data, dict):
                        for v in data.values():
                            if self._is_valid_baked_entry(v, self._doc.page_count):
                                pno = int(v["geom"][0])
                                xref = int(v["xref"])
                                try:
                                    self._doc[pno].delete_image(xref)
                                except Exception as exc:
                                    logger.warning(
                                        "Failed deleting legacy baked image xref %s on page %s: %s",
                                        xref,
                                        pno,
                                        exc,
                                    )
                except Exception as exc:
                    logger.warning("Ignoring invalid pdf_studio_baked_images.json: %s", exc)

    def render_page_with_annotations(
        self,
        page_num: int,
        zoom: float = 1.0,
        reading_mode: str = "dark",
        max_zoom: float = 4.0,
    ) -> Image.Image:
        """Render a single page with all current annotations composited, without caching."""
        with self._lock:
            self._ensure_open()
            if page_num < 0 or page_num >= self._doc.page_count:
                raise PDFStudioError(f"Page {page_num + 1} is out of range.")
            if not math.isfinite(zoom):
                zoom = 1.0
            eff_zoom = max(0.25, min(max_zoom, float(zoom)))

            tmp = pymupdf.open()
            try:
                tmp.insert_pdf(self._doc, from_page=page_num, to_page=page_num)
                self._apply_annotations_to_doc(tmp, page_map={0: page_num})
                page = tmp[0]
                rect = page.rect
                max_pixels = 25_000_000
                if rect.width > 0 and rect.height > 0:
                    est_pixels = (rect.width * eff_zoom) * (rect.height * eff_zoom)
                    if est_pixels > max_pixels:
                        eff_zoom = math.sqrt(max_pixels / (rect.width * rect.height))
                mat = pymupdf.Matrix(eff_zoom, eff_zoom)
                pix = page.get_pixmap(matrix=mat, alpha=False)
                photo_boxes_px: List[Tuple[int, int, int, int]] = []
                if reading_mode == "dark":
                    try:
                        for info in page.get_images(full=True):
                            xref = info[0]
                            for bbox in page.get_image_rects(xref):
                                photo_boxes_px.append(
                                    (
                                        int(bbox.x0 * eff_zoom),
                                        int(bbox.y0 * eff_zoom),
                                        int(bbox.x1 * eff_zoom),
                                        int(bbox.y1 * eff_zoom),
                                    )
                                )
                    except Exception:
                        pass
            finally:
                tmp.close()

        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        return apply_reading_mode(img, reading_mode, photo_boxes_px=photo_boxes_px)

    @staticmethod
    def _strip_previous_studio_annots(doc: pymupdf.Document) -> Dict[str, Dict[str, Any]]:
        for page in doc:
            to_delete = []
            for annot in page.annots() or []:
                info = annot.info or {}
                if info.get("subject") == "PDFStudio":
                    to_delete.append(annot)
            for annot in to_delete:
                page.delete_annot(annot)
        baked_name = "pdf_studio_baked_images.json"
        if baked_name in doc.embfile_names():
            try:
                data = json.loads(doc.embfile_get(baked_name).decode("utf-8"))
                if isinstance(data, dict):
                    return {
                        str(k): v
                        for k, v in data.items()
                        if PDFDocumentWrapper._is_valid_baked_entry(v, doc.page_count)
                    }
            except Exception as exc:
                logger.warning("Ignoring invalid pdf_studio_baked_images.json: %s", exc)
        return {}

    def _apply_annotations_to_doc(
        self,
        doc: pymupdf.Document,
        prev_baked: Optional[Dict[str, Dict[str, Any]]] = None,
        page_map: Optional[Dict[int, int]] = None,
    ) -> None:
        font_map = {
            "Inter": "helv",
            "Arial": "helv",
            "Times New Roman": "times",
            "Courier New": "cour",
            "Verdana": "helv",
        }
        for page_num in range(doc.page_count):
            page = doc[page_num]
            real_page = page_map[page_num] if page_map is not None else page_num
            annots = self.annotations.get_page_annotations(real_page)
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
                        if not getattr(item, "visible", True):
                            continue
                        rect = pymupdf.Rect(
                            item.x,
                            item.y,
                            item.x + max(10.0, item.width),
                            item.y + max(10.0, item.height),
                        )
                        a = page.add_stamp_annot(rect, stamp=item.image_bytes)
                        a.set_info(subject="PDFStudio", title="Image")
                        a.update()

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
                    logger.error("Failed embedding annotation %s: %s", item.id, exc)
                    raise PDFStudioError(f"Failed to save annotation ({item.kind}): {exc}") from exc

        baked_name = "pdf_studio_baked_images.json"
        if baked_name in doc.embfile_names():
            doc.embfile_del(baked_name)
