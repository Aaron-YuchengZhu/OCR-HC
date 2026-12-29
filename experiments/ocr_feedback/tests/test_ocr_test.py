"""识别窗口（ocr_test.build_result）单元测试：evidence → 逐行逐列表格。"""

import unittest

from feedback_engine import ocr_test


class OcrTestBuildResultTest(unittest.TestCase):
    def test_build_result_groups_rows_and_columns(self):
        ev = {
            "records": [
                {"grid_row": 1, "grid_col": 0, "field_name": "镀膜工号", "raw_ocr": "A1", "confidence": 0.9,
                 "business_rule_flags": []},
                {"grid_row": 1, "grid_col": 2, "field_name": "订单编号", "raw_ocr": "TOO", "confidence": 0.95,
                 "business_rule_flags": [{"code": "OCR_LOW_CONFIDENCE"}]},
                {"grid_row": 1, "grid_col": 2, "field_name": "订单编号", "raw_ocr": "TOO-1", "confidence": 0.5,
                 "business_rule_flags": []},
                {"grid_row": 2, "grid_col": 2, "field_name": "订单编号", "raw_ocr": "", "confidence": 0.0,
                 "business_rule_flags": []},
            ]
        }
        res = ocr_test.build_result(ev, {"elapsed_seconds": 12.3})
        self.assertEqual(res["columns"], ["镀膜工号", "订单编号"])
        self.assertEqual([r["grid_row"] for r in res["rows"]], [1, 2])
        # 同一格多条取置信度高的一条
        self.assertEqual(res["rows"][0]["cells"]["订单编号"]["text"], "TOO")
        self.assertEqual(res["rows"][0]["cells"]["订单编号"]["flags"], ["OCR_LOW_CONFIDENCE"])
        self.assertEqual(res["summary"]["records"], 4)
        self.assertEqual(res["summary"]["rows"], 2)
        self.assertEqual(res["summary"]["elapsed"], 12.3)


if __name__ == "__main__":
    unittest.main()
