"""Regression coverage for production-safe lens dictionary approvals."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[3] / "production" / "加硬表识别" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import abbr_map  # noqa: E402

from feedback_engine.dict_csv import _truth_is_closed_lens  # noqa: E402
from feedback_engine.dict_csv import _lens_features, _lens_similarity  # noqa: E402


class LensDictionaryGuardTest(unittest.TestCase):
    def test_canonical_truth_is_accepted(self):
        self.assertTrue(_truth_is_closed_lens("1.60MR-8球模UV++PLUS", abbr_map))

    def test_noncanonical_truth_cannot_validate_itself_via_raw_mapping(self):
        # A bad raw->truth row may make norm_lens return ok=True for the bad
        # truth itself. The approval guard must still require a closed-set value.
        self.assertFalse(_truth_is_closed_lens("1.602MR-8球模uv+Plus", abbr_map))

    def test_spherical_base_vs_module_are_two_classes(self):
        # 1.60球 = 球面基片，1.60球模 = 球面模块，两类不同，近似命中不能互串
        self.assertEqual(_lens_features("1.60球")["sph"], "球")
        self.assertEqual(_lens_features("1.60球模")["sph"], "球模")
        self.assertEqual(_lens_features("1.60MR-8非球")["sph"], "非")
        s_base = _lens_similarity("1.60球", "1.60MR-8球", "1.60MR-8球")
        s_mod = _lens_similarity("1.60球", "1.60MR-8球模", "1.60MR-8球模")
        self.assertGreater(s_base, s_mod)
        s_mod2 = _lens_similarity("1.60球模", "1.60MR-8球模", "1.60MR-8球模")
        s_base2 = _lens_similarity("1.60球模", "1.60MR-8球", "1.60MR-8球")
        self.assertGreater(s_mod2, s_base2)


if __name__ == "__main__":
    unittest.main()
