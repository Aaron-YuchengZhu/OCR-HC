"""Regression tests for production abbr_map.norm_lens()."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[3] / "production" / "加硬表识别" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import abbr_map  # noqa: E402


class NormLensTest(unittest.TestCase):
    def test_whole_and_lens_canonical_values_are_stable(self):
        for value in sorted(set(abbr_map.GOLD_WHOLE.values()) | set(abbr_map.GOLD_LENS.values())):
            self.assertEqual(abbr_map.norm_lens(value), (value, True), value)

    def test_refractive_extra_digit_maps_to_known_target(self):
        cases = {
            "1.672-10": "1.67MR-10非",
            "1.602-81P": "1.60MR-8非PLUS",
            "1.602-852": "1.60MR-8球",
            "1.602-8uP": "1.60MR-8球模UV++PLUS",
            "1.601s.-8": "1.60MR-8非UV++",
            "1.491stur400": "1.499球UV400",
        }
        for raw, target in cases.items():
            self.assertEqual(abbr_map.norm_lens(raw), (target, True), raw)

    def test_abbreviation_does_not_grab_canonical_mr_tail(self):
        self.assertEqual(abbr_map.norm_lens("1.60MR-8非"), ("1.60MR-8非", True))
        self.assertEqual(abbr_map.norm_lens("1.67MR-10非球"), ("1.67MR-10非球", True))

    def test_ambiguous_input_stays_uncertain(self):
        self.assertEqual(abbr_map.norm_lens("1.60-8"), ("1.60-8", False))


if __name__ == "__main__":
    unittest.main()
