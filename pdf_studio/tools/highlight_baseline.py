"""Baseline benchmark and golden PNG generator for highlight multiply & RGBA overlay."""

from __future__ import annotations

import sys
import time
import tracemalloc
from pathlib import Path
from typing import List, Tuple

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.darkmode_baseline import _make_pages  # noqa: E402
from ui.highlight_blend import apply_highlight_multiply  # noqa: E402

GOLDEN_HL_DIR = ROOT / "tools" / "golden_highlight"


def _build_cases():
    all_pages = {name: im for name, im, _ in _make_pages()}
    subset = ["plain_text", "scanned", "photo_page", "table", "landscape", "tiny_page"]
    return [(n, all_pages[n]) for n in subset]


def _run_multiply_case(im: Image.Image, rects_groups: List[Tuple[List[Tuple[float, float, float, float]], str, float]]) -> Image.Image:
    out = im.copy().convert("RGB")
    for rects, color, op in rects_groups:
        apply_highlight_multiply(out, rects, color, op)
    return out


def _run_overlay_case(w: int, h: int, ops: List[Tuple[int, float, float, float, float, int, int, int, int]]) -> Image.Image:
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay, "RGBA")
    for kind, x0, y0, x1, y1, r, g, b, a in ops:
        if x1 < x0 or y1 < y0:
            continue
        if kind == 0:
            odraw.rectangle([x0, y0, x1, y1], fill=(r, g, b, a))
        else:
            odraw.ellipse([x0, y0, x1, y1], fill=(r, g, b, a))
    return overlay


def main() -> None:
    GOLDEN_HL_DIR.mkdir(parents=True, exist_ok=True)
    pages = _build_cases()
    print(f"\n=== Highlight Baseline (Python) ===")
    print(f"{'Case':<34} {'Time (ms)':>10} {'Peak MB':>10}")
    print("-" * 56)
    total_ms = 0.0

    for name, im in pages:
        w, h = im.size
        mul_cases = [
            ("one_box", [([(10, 10, min(w - 2, 200), min(h - 2, 80))], "#FFFF99", 0.35)]),
            ("two_colors_overlap", [
                ([(20, 20, min(w - 2, 160), min(h - 2, 100))], "#FFFF99", 0.5),
                ([(50, 30, min(w - 2, 190), min(h - 2, 120))], "#80DEEA", 0.2),
            ]),
            ("edge_cases", [
                ([(-20, -10, 60, 60), (w - 30, h - 30, w + 40, h + 40), (40, 40, 40, 40), (80, 80, 20, 20)], "#A5D6A7", 1.0),
            ]),
        ]
        for cname, groups in mul_cases:
            tracemalloc.start()
            t0 = time.perf_counter()
            out = _run_multiply_case(im, groups)
            ms = (time.perf_counter() - t0) * 1000.0
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            total_ms += ms
            out.save(GOLDEN_HL_DIR / f"mul_{name}_{cname}.png")
            print(f"mul_{name}_{cname:<22} {ms:10.2f} {peak / (1024 * 1024):10.2f}")

        ov_ops = [
            (0, 10.2, 10.4, min(w - 2, 120.7), min(h - 2, 50.8), 255, 152, 0, 130),
            (0, 30.0, 20.0, min(w - 2, 180.0), min(h - 2, 90.0), 66, 165, 245, 95),
            (0, 15.0, 40.0, min(w - 2, 90.0), min(h - 2, 110.0), 233, 69, 96, 85),
            (1, 20.0, 20.0, min(w - 2, 110.0), min(h - 2, 100.0), 76, 175, 80, 120),
        ]
        tracemalloc.start()
        t0 = time.perf_counter()
        ov = _run_overlay_case(w, h, ov_ops)
        ms = (time.perf_counter() - t0) * 1000.0
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        total_ms += ms
        ov.save(GOLDEN_HL_DIR / f"ov_{name}_all.png")
        print(f"ov_{name}_all{'':<24} {ms:10.2f} {peak / (1024 * 1024):10.2f}")

    print("-" * 56)
    print(f"{'TOTAL':<34} {total_ms:10.2f}")


if __name__ == "__main__":
    main()
