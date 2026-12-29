"""Baseline benchmark and golden PNG generator for apply_reading_mode(mode='dark')."""

from __future__ import annotations

import os
import sys
import time
import tracemalloc
from pathlib import Path
from typing import List, Tuple

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.pdf_engine import apply_reading_mode  # noqa: E402

GOLDEN_DIR = ROOT / "tools" / "golden"


def _make_pages() -> List[Tuple[str, Image.Image, List[Tuple[int, int, int, int]]]]:
    pages: List[Tuple[str, Image.Image, List[Tuple[int, int, int, int]]]] = []

    # 1. Plain text page (white bg, dark text bands)
    im = Image.new("RGB", (1500, 1950), (255, 255, 255))
    d = ImageDraw.Draw(im)
    for y in range(100, 1850, 36):
        d.rectangle([100, y, 1380 - (y * 17) % 300, y + 14], fill=(20, 20, 24))
    pages.append(("plain_text", im, []))

    # 2. Scanned page (off-white noisy paper, p95 ~ 0.88)
    rng = np.random.default_rng(1)
    arr = np.full((1500, 1100, 3), [226, 221, 208], dtype=np.int16)
    arr += rng.integers(-10, 10, size=arr.shape)
    im = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")
    d = ImageDraw.Draw(im)
    for y in range(80, 1400, 40):
        d.rectangle([80, y, 1000, y + 12], fill=(40, 38, 35))
    pages.append(("scanned", im, []))

    # 3. Page with photo box (white page + colorful dark photo region)
    im = Image.new("RGB", (1500, 1950), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([120, 120, 1380, 200], fill=(15, 15, 20))
    px0, py0, px1, py1 = 200, 400, 1300, 1200
    yy, xx = np.mgrid[0 : py1 - py0, 0 : px1 - px0]
    photo = np.stack(
        [
            (xx * 255 // (px1 - px0)).astype(np.uint8),
            (yy * 255 // (py1 - py0)).astype(np.uint8),
            ((xx + yy) * 127 // (px1 - px0 + py1 - py0)).astype(np.uint8),
        ],
        axis=-1,
    )
    im.paste(Image.fromarray(photo, "RGB"), (px0, py0))
    pages.append(("photo_page", im, [(px0, py0, px1, py1)]))

    # 4. Table page
    im = Image.new("RGB", (1500, 1950), (255, 255, 255))
    d = ImageDraw.Draw(im)
    for r in range(15):
        y = 150 + r * 100
        d.line([100, y, 1400, y], fill=(60, 60, 70), width=3)
    for c in range(6):
        x = 100 + c * 260
        d.line([x, 150, x, 1550], fill=(60, 60, 70), width=3)
    pages.append(("table", im, []))

    # 5. Already-dark page (median L < 0.38)
    im = Image.new("RGB", (1500, 1950), (22, 24, 34))
    d = ImageDraw.Draw(im)
    d.rectangle([120, 200, 1380, 300], fill=(210, 215, 230))
    d.ellipse([500, 600, 1000, 1100], fill=(40, 120, 220))
    pages.append(("already_dark", im, []))

    # 6. Landscape page
    im = Image.new("RGB", (2100, 1200), (252, 252, 250))
    d = ImageDraw.Draw(im)
    d.rectangle([100, 100, 2000, 1100], outline=(30, 80, 160), width=8)
    d.rectangle([200, 300, 1900, 500], fill=(200, 60, 60))
    pages.append(("landscape", im, []))

    # 7. Nearly blank page
    im = Image.new("RGB", (1200, 1600), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([500, 790, 700, 810], fill=(10, 10, 10))
    pages.append(("nearly_blank", im, []))

    # 8. Colored diagram
    im = Image.new("RGB", (1500, 1500), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.ellipse([150, 150, 750, 750], fill=(230, 50, 60))
    d.rectangle([700, 300, 1350, 950], fill=(30, 140, 240))
    d.polygon([(400, 1300), (900, 700), (1200, 1300)], fill=(40, 190, 90))
    pages.append(("colored_diagram", im, []))

    # 9. Huge page (3200x4000 = 12.8 MP)
    im = Image.new("RGB", (3200, 4000), (250, 250, 250))
    d = ImageDraw.Draw(im)
    for y in range(200, 3800, 80):
        d.rectangle([200, y, 3000, y + 25], fill=(30, 35, 45))
    pages.append(("huge_page", im, []))

    # 10. Tiny page
    im = Image.new("RGB", (120, 160), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([10, 20, 110, 140], fill=(50, 100, 180))
    pages.append(("tiny_page", im, []))

    return pages


def main() -> None:
    label = sys.argv[1] if len(sys.argv) > 1 else "baseline"
    save_golden = label == "baseline"
    if save_golden:
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)

    pages = _make_pages()
    print(f"\n=== Dark Mode Benchmark ({label}) ===")
    print(f"{'Page':<18} {'Size':<12} {'Time (ms)':>10} {'Peak MB':>10}")
    print("-" * 54)
    total_ms = 0.0
    for name, im, boxes in pages:
        tracemalloc.start()
        t0 = time.perf_counter()
        out = apply_reading_mode(im, "dark", photo_boxes_px=boxes)
        ms = (time.perf_counter() - t0) * 1000.0
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        total_ms += ms
        if save_golden:
            out.save(GOLDEN_DIR / f"{name}.png")
        print(f"{name:<18} {im.width}x{im.height:<6} {ms:10.2f} {peak / (1024 * 1024):10.2f}")
    print("-" * 54)
    print(f"{'TOTAL':<18} {'':<12} {total_ms:10.2f}")


if __name__ == "__main__":
    main()
