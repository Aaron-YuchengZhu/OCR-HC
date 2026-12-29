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
            # 2026-12-25 22:28 WebUI 人工确认：1.672-10 → 1.67MR-10非球（写进生产领域映射表.csv，golden 自检通过）
            "1.672-10": "1.67MR-10非球",
            # 2026-12-28 词典页改判：1.602-81P → 1.60MR-8非UV++PLUS（以生产领域映射表.csv 为准）
            "1.602-81P": "1.60MR-8非UV++PLUS",
            "1.602-852": "1.60MR-8球",
            "1.602-8uP": "1.60MR-8球模UV++PLUS",
            "1.601s.-8": "1.60MR-8非UV++",
            # 以生产领域映射表.csv 人工确认值为准（2026-12-24 口径对齐）
            "1.491stur400": "1.499 球模 uv400",
        }
        for raw, target in cases.items():
            self.assertEqual(abbr_map.norm_lens(raw), (target, True), raw)

    def test_abbreviation_does_not_grab_canonical_mr_tail(self):
        self.assertEqual(abbr_map.norm_lens("1.60MR-8非"), ("1.60MR-8非", True))
        self.assertEqual(abbr_map.norm_lens("1.67MR-10非球"), ("1.67MR-10非球", True))

    def test_ambiguous_input_stays_uncertain(self):
        # 2026-12-28：1.60-8 已被人工确认并写入生产领域映射表（→1.60MR-8球），不再算歧义；换一个未入表的写法验证不确定性保留
        self.assertEqual(abbr_map.norm_lens("1.60-9"), ("1.60-9", False))


if __name__ == "__main__":
    unittest.main()
