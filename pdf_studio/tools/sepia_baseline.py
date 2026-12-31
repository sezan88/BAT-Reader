"""Baseline benchmark and golden PNG generator for apply_reading_mode(mode='sepia')."""

from __future__ import annotations

import sys
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.pdf_engine import apply_reading_mode  # noqa: E402
from tools.darkmode_baseline import _make_pages  # noqa: E402

GOLDEN_SEPIA_DIR = ROOT / "tools" / "golden_sepia"


def main() -> None:
    label = sys.argv[1] if len(sys.argv) > 1 else "baseline"
    save_golden = label == "baseline"
    if save_golden:
        GOLDEN_SEPIA_DIR.mkdir(parents=True, exist_ok=True)

    pages = _make_pages()
    print(f"\n=== Sepia Mode Benchmark ({label}) ===")
    print(f"{'Page':<18} {'Size':<12} {'Time (ms)':>10} {'Peak MB':>10}")
    print("-" * 54)
    total_ms = 0.0
    for name, im, _boxes in pages:
        tracemalloc.start()
        t0 = time.perf_counter()
        out = apply_reading_mode(im, "sepia")
        ms = (time.perf_counter() - t0) * 1000.0
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        total_ms += ms
        if save_golden:
            out.save(GOLDEN_SEPIA_DIR / f"{name}.png")
        print(f"{name:<18} {im.width}x{im.height:<6} {ms:10.2f} {peak / (1024 * 1024):10.2f}")
    print("-" * 54)
    print(f"{'TOTAL':<18} {'':<12} {total_ms:10.2f}")


if __name__ == "__main__":
    main()
