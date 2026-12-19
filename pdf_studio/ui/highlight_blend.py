"""Pure PIL multiply-blend helper for readable highlights at high opacity."""

from __future__ import annotations

from typing import Iterable, Tuple

from PIL import Image, ImageChops


def _parse_hex_rgb(color_hex: str) -> Tuple[int, int, int]:
    h = color_hex.lstrip("#")
    if len(h) != 6:
        return (255, 255, 153)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def apply_highlight_multiply(
    page_img: Image.Image,
    rects_px: Iterable[Tuple[float, float, float, float]],
    color_hex: str,
    opacity: float,
) -> None:
    """Apply multiply-blended highlight rectangles in-place on an RGB PIL image."""
    op = max(0.0, min(1.0, float(opacity)))
    if op <= 0.0:
        return

    w, h = page_img.size
    rgb = _parse_hex_rgb(color_hex)

    for r in rects_px:
        x0 = max(0, min(w, int(round(min(r[0], r[2])))))
        y0 = max(0, min(h, int(round(min(r[1], r[3])))))
        x1 = max(0, min(w, int(round(max(r[0], r[2])))))
        y1 = max(0, min(h, int(round(max(r[1], r[3])))))
        if x1 <= x0 or y1 <= y0:
            continue

        region = page_img.crop((x0, y0, x1, y1))
        solid = Image.new("RGB", region.size, rgb)
        blended = ImageChops.multiply(region, solid)
        if op >= 1.0:
            page_img.paste(blended, (x0, y0))
        else:
            page_img.paste(Image.blend(region, blended, op), (x0, y0))
