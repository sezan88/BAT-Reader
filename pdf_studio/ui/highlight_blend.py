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
    if batfx_dark is None or (
        not hasattr(batfx_dark, "multiply_highlights_inplace")
        and not hasattr(batfx_dark, "multiply_highlights")
    ):
        if not _WARNED_MISSING:
            _WARNED_MISSING = True
            logger.warning("batfx_dark.multiply_highlights missing; skipping multiply blend")
        return

    w, h = page_img.size
    if w <= 0 or h <= 0:
        return

    rust_groups: List[Tuple[List[Tuple[int, int, int, int]], Tuple[int, int, int], float]] = []
    for rects_px, color_hex, opacity in groups:
        op = max(0.0, min(1.0, float(opacity)))
        if op <= 0.0:
            continue
        rgb = _parse_hex_rgb(color_hex)
        raw_rects = [
            (
                int(round(min(r[0], r[2]))),
                int(round(min(r[1], r[3]))),
                int(round(max(r[0], r[2]))),
                int(round(max(r[1], r[3]))),
            )
            for r in rects_px
        ]
        if raw_rects:
            rust_groups.append((raw_rects, rgb, op))

    if not rust_groups:
        return

    rgb_img = page_img if page_img.mode == "RGB" else page_img.convert("RGB")
    if hasattr(batfx_dark, "multiply_highlights_inplace"):
        # Single mutable buffer reused in-place by Rust (no crop/paste/to_vec allocations)
        buf = bytearray(rgb_img.tobytes())
        batfx_dark.multiply_highlights_inplace(buf, w, h, rust_groups)
        if page_img.mode == "RGB":
            page_img.frombytes(buf)
        else:
            page_img.paste(Image.frombytes("RGB", (w, h), buf))
    else:
        res = batfx_dark.multiply_highlights(rgb_img.tobytes(), w, h, rust_groups)
        if page_img.mode == "RGB":
            page_img.frombytes(res)
        else:
            page_img.paste(Image.frombytes("RGB", (w, h), res))


def apply_highlight_multiply(
    page_img: Image.Image,
    rects_px: Iterable[Tuple[float, float, float, float]],
    color_hex: str,
    opacity: float,
) -> None:
    """Apply multiply-blended highlight rectangles in-place on an RGB PIL image."""
    apply_highlights_multiply(page_img, [(rects_px, color_hex, opacity)])
