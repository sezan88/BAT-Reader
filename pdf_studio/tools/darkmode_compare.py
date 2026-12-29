"""Pixel-by-pixel parity checker for Rust batfx_dark vs golden Python PNGs."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import batfx_dark  # noqa: E402
from core.pdf_engine import apply_reading_mode  # noqa: E402
from tools.darkmode_baseline import GOLDEN_DIR, _make_pages  # noqa: E402


def main() -> None:
    pages = _make_pages()
    print(f"\n{'Page':<18} {'Max Diff':>10} {'Mean Diff':>10} {'>1 px':>10} {'Status':>8}")
    print("-" * 60)
    all_pass = True
    for name, im, boxes in pages:
        golden = np.asarray(Image.open(GOLDEN_DIR / f"{name}.png").convert("RGB"), dtype=np.int16)
        new_im = apply_reading_mode(im, "dark", photo_boxes_px=boxes)
        actual = np.asarray(new_im.convert("RGB"), dtype=np.int16)
        diff = np.abs(actual - golden)
        max_d = int(diff.max())
        mean_d = float(diff.mean())
        gt1 = int((diff.max(axis=-1) > 1).sum())
        ok = max_d <= 2 and mean_d < 0.1
        if not ok:
            all_pass = False
        print(f"{name:<18} {max_d:10d} {mean_d:10.5f} {gt1:10d} {'PASS' if ok else 'FAIL':>8}")

    # Edge-case tests
    print("\n--- Edge Case Tests ---")
    # 1x1 image
    r1 = batfx_dark.dark_filter(bytes([255, 255, 255]), 1, 1, 1, 1.0, [])
    assert len(r1) == 3, f"expected 3 bytes, got {len(r1)}"
    print("1x1 image: PASS")

    # 0-byte input -> ValueError
    try:
        batfx_dark.dark_filter(b"", 0, 0, 1, 1.0, [])
        print("0-byte input: FAIL (no error)")
        all_pass = False
    except ValueError:
        print("0-byte input: PASS (ValueError)")

    # Wrong buffer size -> ValueError
    try:
        batfx_dark.dark_filter(b"1234", 2, 2, 1, 1.0, [])
        print("wrong buffer size: FAIL (no error)")
        all_pass = False
    except ValueError:
        print("wrong buffer size: PASS (ValueError)")

    # 50 photo boxes
    boxes50 = [(i * 5, i * 5, i * 5 + 30, i * 5 + 30) for i in range(50)]
    r50 = batfx_dark.dark_filter(bytes([120] * (500 * 500 * 3)), 500, 500, 1, 1.0, boxes50)
    assert len(r50) == 500 * 500 * 3
    print("50 photo boxes: PASS")

    if not all_pass:
        raise SystemExit(1)
    print("\nALL PARITY & EDGE TESTS PASSED!")


if __name__ == "__main__":
    main()
