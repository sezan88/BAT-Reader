import math
import os
import sys
import tkinter as tk
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui.recent_grid import MAX_TILE, MIN_TILE, RecentGrid, compute_layout


class TestRecentGridPure(unittest.TestCase):
    def test_compute_layout_widths_and_counts(self):
        for w in (300, 546, 700, 900, 1280, 1600, 1920):
            for n in (0, 1, 5, 12, 48):
                cols, tile, x0, rows, ch = compute_layout(w, n, scale=1.0)
                self.assertGreaterEqual(cols, 1)
                self.assertGreaterEqual(tile, MIN_TILE)
                self.assertLessEqual(tile, MAX_TILE)
                self.assertEqual(rows, math.ceil(n / cols) if n > 0 else 0)
                if w >= 1280:
                    self.assertGreaterEqual(cols, 5)
                if w >= 1920:
                    self.assertGreaterEqual(cols, 7)
                if w >= 900:
                    self.assertGreaterEqual(cols, 3)


class TestRecentGridWidget(unittest.TestCase):
    def test_debug_layout_and_resize(self):
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("No display available")
            return
        try:
            root.geometry("1280x700")
            grid = RecentGrid(root, on_open_file=lambda _p: None)
            grid.pack(fill="both", expand=True)
            entries = [{"file_path": f"C:/fake_{i}.pdf", "file_name": f"doc_{i}.pdf", "page_count": 3} for i in range(12)]
            grid.set_entries(entries)
            root.update()
            grid._recompute_and_draw(force=True)
            dl = grid.debug_layout()
            self.assertGreaterEqual(dl["cols"], 5)
            self.assertEqual(dl["item_count"], 12)
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
