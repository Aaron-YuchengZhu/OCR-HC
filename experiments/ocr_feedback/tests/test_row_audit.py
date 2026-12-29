"""全量一致性审计（row_audit）判定逻辑单元测试。

重点覆盖本次治理新增/修正的四类判定：
1. 空白格幻觉（灰度标准差判据）——不能算漏识；
2. OCR 漏读尾数（173 读成 17）——不能建议把入库值改短；
3. 表头行被当成数据行——单独标记，不混进普通异常；
4. 跨批次交叉验证行序错位——最硬的错位证据。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

FEEDBACK_DIR = Path(__file__).resolve().parents[1]
if str(FEEDBACK_DIR) not in sys.path:
    sys.path.insert(0, str(FEEDBACK_DIR))

from feedback_engine import row_audit as ra  # noqa: E402


class TestLineNoise(unittest.TestCase):
    def test_single_line_chars_are_noise(self):
        for t in ("L", "一", "_", "丨", "|", "-", "丄", "l", "I"):
            self.assertTrue(ra.is_line_noise(t), t)

    def test_real_content_is_not_noise(self):
        for t in ("173", "1.602-8球", "10.5", "609:60", "PH", "S22/S7A2/ak"):
            self.assertFalse(ra.is_line_noise(t), t)

    def test_empty_is_noise(self):
        self.assertTrue(ra.is_line_noise(""))
        self.assertTrue(ra.is_line_noise(None))


class TestDigitPrefixRelation(unittest.TestCase):
    def test_visible_is_prefix_of_final(self):
        # OCR 漏读尾数：图片读数 17，入库 173
        self.assertEqual(ra.digit_prefix_relation("17", "173"), "visible_prefix")
        self.assertEqual(ra.digit_prefix_relation("98", "983"), "visible_prefix")

    def test_final_is_prefix_of_visible(self):
        # 入库值被截短
        self.assertEqual(ra.digit_prefix_relation("173", "17"), "final_prefix")

    def test_unrelated(self):
        self.assertEqual(ra.digit_prefix_relation("111", "222"), "")
        self.assertEqual(ra.digit_prefix_relation("173", "173"), "")
        self.assertEqual(ra.digit_prefix_relation("", "173"), "")


class TestHeaderDetection(unittest.TestCase):
    def test_field_name_itself(self):
        self.assertTrue(ra.is_header_value("报废", "报废"))
        self.assertTrue(ra.is_header_value("B", "B"))

    def test_truncated_field_name(self):
        # 「加硬点划伤」列填了「加硬点」
        self.assertTrue(ra.is_header_value("加硬点", "加硬点划伤"))

    def test_real_value_not_header(self):
        self.assertFalse(ra.is_header_value("173", "旋涂"))
        self.assertFalse(ra.is_header_value("TOO-订单要", "订单编号"))

    def test_looks_like_header_text(self):
        self.assertTrue(ra.looks_like_header_text("检验结果"))
        self.assertTrue(ra.looks_like_header_text("完成检验工号"))
        self.assertFalse(ra.looks_like_header_text("173"))
        self.assertFalse(ra.looks_like_header_text("1.602-8球"))


class TestInkRatio(unittest.TestCase):
    def test_blank_cell_has_low_std(self):
        import numpy as np

        blank = np.full((60, 120, 3), 200, dtype=np.uint8)
        ink, gstd = ra.ink_ratio(blank)
        self.assertLess(gstd, ra.BLANK_STD_THRESHOLD)

    def test_content_has_high_std(self):
        import numpy as np

        img = np.full((60, 120, 3), 200, dtype=np.uint8)
        img[20:40, 30:60] = 20        # 一块深色笔画
        img[26:34, 40:70] = 10        # 更深的一笔
        _ink, gstd = ra.ink_ratio(img)
        self.assertGreater(gstd, ra.BLANK_STD_THRESHOLD)

    def test_empty_input(self):
        self.assertEqual(ra.ink_ratio(None), (0.0, 0.0))


class TestCrossBatchAlign(unittest.TestCase):
    """跨批次交叉验证：同图两批次，其中一批真值整体错位一行。"""

    @staticmethod
    def _rows(batch_id, finals, bbox_base=0):
        out = []
        for (gr, gc), fv in finals.items():
            out.append({
                "record_id": f"{batch_id}-{gr}-{gc}",
                "batch_id": batch_id,
                "image_path": "same.jpg",
                "grid_row": gr,
                "grid_col": gc,
                "field_name": f"f{gc}",
                "field_type": "number",
                "final_value": fv,
                "bbox": json.dumps([bbox_base, gr * 10, bbox_base + 50, gr * 10 + 8]),
            })
        return out

    def _visible(self, rows, values):
        return {r["record_id"]: {"text": values[(r["grid_row"], r["grid_col"])],
                                  "conf": 0.9, "error": None, "gstd": 40.0}
                for r in rows}

    def test_detects_downward_shift(self):
        import json

        # 图片真值：r1=1157 r2=1963 r3=1023
        good = {(1, 3): "1157", (2, 3): "1963", (3, 3): "1023",
                (1, 7): "1118", (2, 7): "1949.5", (3, 7): "984"}
        # 坏批次：r1 存了 r2 的值，r2 存了 r3 的值（整体下移一行）
        bad = {(1, 3): "1963", (2, 3): "1023", (3, 3): "1023",
               (1, 7): "1949.5", (2, 7): "984", (3, 7): "984"}
        rows = self._rows("b_good", good) + self._rows("b_bad", bad)
        # 让两批次 bbox 集合完全一致（同一张图）
        for r in rows:
            r["bbox"] = json.dumps([0, r["grid_row"] * 10, 50, r["grid_row"] * 10 + 8])
        vis = self._visible(rows, good)
        out = ra.cross_batch_align(rows, vis, set())
        keys = [k for k in out if k[0] == "b_bad"]
        self.assertTrue(keys, f"未检出下移错位: {out}")
        info = out[keys[0]]
        self.assertEqual(info["rows"]["1"]["shift"], 1)
        self.assertEqual(info["rows"]["2"]["shift"], 1)

    def test_no_shift_when_aligned(self):
        import json

        vals = {(1, 3): "1157", (2, 3): "1963", (3, 3): "1023",
                (1, 7): "1118", (2, 7): "1949.5", (3, 7): "984"}
        rows = self._rows("b_a", vals) + self._rows("b_b", dict(vals))
        for r in rows:
            r["bbox"] = json.dumps([0, r["grid_row"] * 10, 50, r["grid_row"] * 10 + 8])
        vis = self._visible(rows, vals)
        out = ra.cross_batch_align(rows, vis, set())
        self.assertEqual(out, {})


if __name__ == "__main__":
    unittest.main()
