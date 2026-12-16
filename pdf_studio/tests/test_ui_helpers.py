import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui.splash import GRADIENT_STOPS, _hex_to_rgb, build_gradient_strip, oklab_to_rgb, rgb_to_oklab


def compute_columns(width: int, card_w: int = 168, gap: int = 16) -> int:
    return max(1, math.floor((width + gap) / max(1, card_w + gap)))


class TestUI2AndUI3Pure(unittest.TestCase):
    def test_oklab_roundtrip_and_seamless_strip(self):
        for hx in GRADIENT_STOPS:
            r, g, b = _hex_to_rgb(hx)
            L, a, bb = rgb_to_oklab(r, g, b)
            r2, g2, b2 = oklab_to_rgb(L, a, bb)
            self.assertLessEqual(abs(r - r2), 1)
            self.assertLessEqual(abs(g - g2), 1)
            self.assertLessEqual(abs(b - b2), 1)
        strip = build_gradient_strip(120, 8)
        self.assertEqual(strip.size, (240, 8))
        self.assertEqual(strip.getpixel((0, 4)), strip.getpixel((120, 4)))

    def test_compute_columns(self):
        self.assertEqual(compute_columns(300, 168, 16), 1)
        self.assertEqual(compute_columns(560, 168, 16), 3)
        self.assertEqual(compute_columns(1000, 168, 16), 5)
        self.assertEqual(compute_columns(1920, 168, 16), 10)


if __name__ == "__main__":
    unittest.main()
