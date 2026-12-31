"""Rust-backed multiply-blend helper for readable highlights at high opacity."""

from __future__ import annotations

import logging
from typing import Iterable, List, Tuple

from PIL import Image

try:
    import batfx_dark
except Exception:
    batfx_dark = None

logger = logging.getLogger("pdf_studio.highlight_blend")
_WARNED_MISSING = False


def _parse_hex_rgb(color_hex: str) -> Tuple[int, int, int]:
    h = color_hex.lstrip("#")
    if len(h) != 6:
        return (255, 255, 153)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def apply_highlights_multiply(
    page_img: Image.Image,
    groups: Iterable[Tuple[Iterable[Tuple[float, float, float, float]], str, float]],
) -> None:
    """Apply multiple highlight annotation groups in-place on an RGB PIL image using Rust."""
    global _WARNED_MISSING
    if batfx_dark is None or not hasattr(batfx_dark, "multiply_highlights"):
        if not _WARNED_MISSING:
            _WARNED_MISSING = True
            logger.warning("batfx_dark.multiply_highlights missing; skipping multiply blend")
        return

    w, h = page_img.size
    if w <= 0 or h <= 0:
        return

    rust_groups: List[Tuple[List[Tuple[int, int, int, int]], Tuple[int, int, int], float]] = []
    min_x, min_y = w, h
    max_x, max_y = 0, 0

    for rects_px, color_hex, opacity in groups:
        op = max(0.0, min(1.0, float(opacity)))
        if op <= 0.0:
            continue
        rgb = _parse_hex_rgb(color_hex)
        clamped_rects: List[Tuple[int, int, int, int]] = []
        for r in rects_px:
            x0 = max(0, min(w, int(round(min(r[0], r[2])))))
            y0 = max(0, min(h, int(round(min(r[1], r[3])))))
            x1 = max(0, min(w, int(round(max(r[0], r[2])))))
            y1 = max(0, min(h, int(round(max(r[1], r[3])))))
            if x1 <= x0 or y1 <= y0:
                continue
            clamped_rects.append((x0, y0, x1, y1))
            if x0 < min_x:
                min_x = x0
            if y0 < min_y:
                min_y = y0
            if x1 > max_x:
                max_x = x1
            if y1 > max_y:
                max_y = y1
        if clamped_rects:
            rust_groups.append((clamped_rects, rgb, op))

    if not rust_groups or max_x <= min_x or max_y <= min_y:
        return

    # Crop to tight bounding box around all rects so Rust only touches that region
    local_groups = [
        ([(x0 - min_x, y0 - min_y, x1 - min_x, y1 - min_y) for (x0, y0, x1, y1) in rects], rgb, op)
        for rects, rgb, op in rust_groups
    ]
    region = page_img.crop((min_x, min_y, max_x, max_y))
    if region.mode != "RGB":
        region = region.convert("RGB")
    rw, rh = region.size
    res = batfx_dark.multiply_highlights(region.tobytes(), rw, rh, local_groups)
    page_img.paste(Image.frombytes("RGB", (rw, rh), res), (min_x, min_y))


def apply_highlight_multiply(
    page_img: Image.Image,
    rects_px: Iterable[Tuple[float, float, float, float]],
    color_hex: str,
    opacity: float,
) -> None:
    """Apply multiply-blended highlight rectangles in-place on an RGB PIL image."""
    apply_highlights_multiply(page_img, [(rects_px, color_hex, opacity)])
