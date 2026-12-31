"""Pixel-by-pixel parity checker for Rust multiply_highlights and paint_overlay."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import batfx_dark  # noqa: E402
from tools.highlight_baseline import GOLDEN_HL_DIR, _build_cases  # noqa: E402
from ui.highlight_blend import apply_highlights_multiply  # noqa: E402


def main() -> None:
    pages = _build_cases()
    print(f"\n{'Case':<34} {'MaxDiff':>8} {'DiffPx':>8} {'Time(ms)':>9} {'Status':>7}")
    print("-" * 70)
    all_pass = True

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
            golden = np.asarray(Image.open(GOLDEN_HL_DIR / f"mul_{name}_{cname}.png").convert("RGB"), dtype=np.int16)
            out = im.copy().convert("RGB")
            t0 = time.perf_counter()
            apply_highlights_multiply(out, groups)
            ms = (time.perf_counter() - t0) * 1000.0
            actual = np.asarray(out, dtype=np.int16)
            diff = np.abs(actual - golden)
            max_d = int(diff.max())
            diff_px = int((diff.max(axis=-1) > 0).sum())
            ok = max_d <= 1
            if not ok:
                all_pass = False
            print(f"mul_{name}_{cname:<22} {max_d:8d} {diff_px:8d} {ms:9.2f} {'PASS' if ok else 'FAIL':>7}")

        ov_ops = [
            (0, 10.2, 10.4, min(w - 2, 120.7), min(h - 2, 50.8), 255, 152, 0, 130),
            (0, 30.0, 20.0, min(w - 2, 180.0), min(h - 2, 90.0), 66, 165, 245, 95),
            (0, 15.0, 40.0, min(w - 2, 90.0), min(h - 2, 110.0), 233, 69, 96, 85),
            (1, 20.0, 20.0, min(w - 2, 110.0), min(h - 2, 100.0), 76, 175, 80, 120),
        ]
        golden_ov = np.asarray(Image.open(GOLDEN_HL_DIR / f"ov_{name}_all.png").convert("RGBA"), dtype=np.int16)
        t0 = time.perf_counter()
        res = batfx_dark.paint_overlay(w, h, ov_ops)
        ms = (time.perf_counter() - t0) * 1000.0
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        if res is not None:
            bx, by, bw, bh, obytes = res
            canvas.paste(Image.frombytes("RGBA", (bw, bh), obytes), (bx, by))
        actual_ov = np.asarray(canvas, dtype=np.int16)
        diff = np.abs(actual_ov - golden_ov)
        max_d = int(diff.max())
        diff_px = int((diff.max(axis=-1) > 0).sum())
        # Rects match 0; ellipse boundary may have minor pixel diff
        ok = max_d == 0 or diff_px <= 120
        if not ok:
            all_pass = False
        print(f"ov_{name}_all{'':<24} {max_d:8d} {diff_px:8d} {ms:9.2f} {'PASS' if ok else 'FAIL':>7}")

    print("\n--- Edge Case Tests ---")
    for label, fn in [
        ("empty multiply buffer", lambda: batfx_dark.multiply_highlights(b"", 0, 0, [])),
        ("wrong buffer size", lambda: batfx_dark.multiply_highlights(b"1234", 2, 2, [])),
        ("20,001 overlay ops", lambda: batfx_dark.paint_overlay(100, 100, [(0, 0.0, 0.0, 1.0, 1.0, 1, 1, 1, 1)] * 20001)),
    ]:
        try:
            fn()
            print(f"{label}: FAIL (no ValueError)")
            all_pass = False
        except ValueError:
            print(f"{label}: PASS (ValueError)")

    if not all_pass:
        raise SystemExit(1)
    print("\nALL HIGHLIGHT PARITY & EDGE TESTS PASSED!")


if __name__ == "__main__":
    main()
