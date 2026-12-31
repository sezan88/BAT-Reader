"""Pixel-by-pixel parity checker for Rust batfx_dark.sepia_filter vs golden Python PNGs."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import batfx_dark  # noqa: E402
from core.pdf_engine import apply_reading_mode  # noqa: E402
from tools.darkmode_baseline import _make_pages  # noqa: E402
from tools.sepia_baseline import GOLDEN_SEPIA_DIR  # noqa: E402


def main() -> None:
    pages = _make_pages()
    print(f"\n{'Page':<18} {'Max Diff':>10} {'Mean Diff':>10} {'>1 px':>10} {'Status':>8}")
    print("-" * 60)
    all_pass = True
    for name, im, _boxes in pages:
        golden = np.asarray(Image.open(GOLDEN_SEPIA_DIR / f"{name}.png").convert("RGB"), dtype=np.int16)
        new_im = apply_reading_mode(im, "sepia")
        actual = np.asarray(new_im.convert("RGB"), dtype=np.int16)
        diff = np.abs(actual - golden)
        max_d = int(diff.max())
        mean_d = float(diff.mean())
        gt1 = int((diff.max(axis=-1) > 1).sum())
        ok = max_d <= 1
        if not ok:
            all_pass = False
        print(f"{name:<18} {max_d:10d} {mean_d:10.5f} {gt1:10d} {'PASS' if ok else 'FAIL':>8}")

    print("\n--- Edge Case Tests ---")
    r1 = batfx_dark.sepia_filter(bytes([255, 255, 255]), 1, 1)
    assert len(r1) == 3, f"expected 3 bytes, got {len(r1)}"
    print("1x1 image: PASS")

    try:
        batfx_dark.sepia_filter(b"", 0, 0)
        print("0-byte input: FAIL (no error)")
        all_pass = False
    except ValueError:
        print("0-byte input: PASS (ValueError)")

    try:
        batfx_dark.sepia_filter(b"1234", 2, 2)
        print("wrong buffer size: FAIL (no error)")
        all_pass = False
    except ValueError:
        print("wrong buffer size: PASS (ValueError)")

    if not all_pass:
        raise SystemExit(1)
    print("\nALL SEPIA PARITY & EDGE TESTS PASSED!")


if __name__ == "__main__":
    main()
