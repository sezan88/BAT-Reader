"""Unit tests for Edge-style middle-button auto-scroll speed calculation."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui.reader_panel import (
    AUTOSCROLL_DEADZONE_PX,
    AUTOSCROLL_MAX_MULT,
    AUTOSCROLL_MID_PX,
    AUTOSCROLL_SECONDS_PER_PAGE,
    compute_autoscroll_speed,
)


class TestAutoscrollSpeed(unittest.TestCase):
    def test_deadzone_returns_zero(self) -> None:
        self.assertEqual(compute_autoscroll_speed(0.0, 900.0), 0.0)
        self.assertEqual(compute_autoscroll_speed(AUTOSCROLL_DEADZONE_PX, 900.0), 0.0)
        self.assertEqual(compute_autoscroll_speed(-AUTOSCROLL_DEADZONE_PX, 900.0), 0.0)

    def test_mid_distance_equals_base_speed(self) -> None:
        page_h = 750.0
        base = page_h / AUTOSCROLL_SECONDS_PER_PAGE
        self.assertAlmostEqual(compute_autoscroll_speed(AUTOSCROLL_MID_PX, page_h), base)
        self.assertAlmostEqual(compute_autoscroll_speed(-AUTOSCROLL_MID_PX, page_h), -base)

    def test_far_distance_caps_at_max_mult(self) -> None:
        page_h = 900.0
        base = page_h / AUTOSCROLL_SECONDS_PER_PAGE
        self.assertAlmostEqual(
            compute_autoscroll_speed(2000.0, page_h), base * AUTOSCROLL_MAX_MULT
        )
        self.assertAlmostEqual(
            compute_autoscroll_speed(-2000.0, page_h), -base * AUTOSCROLL_MAX_MULT
        )

    def test_scales_with_page_height(self) -> None:
        s1 = compute_autoscroll_speed(AUTOSCROLL_MID_PX, 600.0)
        s2 = compute_autoscroll_speed(AUTOSCROLL_MID_PX, 1200.0)
        self.assertAlmostEqual(s2, s1 * 2.0)


if __name__ == "__main__":
    unittest.main()
