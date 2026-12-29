"""加工要求强约束与歧义 OCR 阻断（2026-12-26 业务规则）。"""

import sqlite3
import unittest
from pathlib import Path

from feedback_engine import dict_csv, memory
from feedback_engine.webui.server import _validate_field_value


class RequirementConstraintTest(unittest.TestCase):
    def test_valid_requirement_values(self):
        for v in ("EI", "EMI", "PEMI", "PSH", "PHC", "PSHHT", "SHHT", "HCT",
                  "蓝PEMI", "蓝PSH", "凸PEMI", "PEMI防雾", "SHHT 防滑膜", "空", "NA", "-",
                  # 2026-12-28 膜层描述：凸蓝膜 / 蓝膜P / 前蓝后绿 / 凸PSHHT
                  "凸蓝膜", "蓝膜P", "前蓝后绿", "PS前蓝后绿", "凸PSHHT", "防雾膜PSH-HT"):
            self.assertTrue(dict_csv.is_valid_requirement_value(v), v)

    def test_invalid_requirement_values(self):
        for v in ("22", "当122", "21-2", "P4", "9917", "加工要求", "p", "yy", "一",
                  "蓝胜m", "防消防"):
            self.assertFalse(dict_csv.is_valid_requirement_value(v), v)

    def test_ambiguous_digit_ocr(self):
        for raw in ("22", "当122", "21-2", "P22", "922"):
            self.assertTrue(dict_csv.is_ambiguous_requirement_ocr(raw), raw)
        for raw in ("PEMI", "蓝PEMI", "by", "一", ""):
            self.assertFalse(dict_csv.is_ambiguous_requirement_ocr(raw), raw)

    def test_backend_validation_rejects_digits_and_header(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute("""CREATE TABLE dict_csv_candidates (
            candidate_id TEXT PRIMARY KEY, field_name TEXT, truth TEXT, status TEXT)""")
        con.execute("INSERT INTO dict_csv_candidates VALUES ('c1','加工要求','EI','approved')")
        self.assertIn("数字", _validate_field_value(con, "加工要求", "text", "22"))
        self.assertIn("数字", _validate_field_value(con, "加工要求", "text", "当122"))
        self.assertIn("英文字母", _validate_field_value(con, "加工要求", "text", "加工要求"))
        # 列级语法允许大小写字母与连字符；人工可确认手写字形，但含数字必须标红
        self.assertIsNone(_validate_field_value(con, "加工要求", "text", "p"))
        self.assertIsNone(_validate_field_value(con, "加工要求", "text", "NA"))
        self.assertIsNone(_validate_field_value(con, "加工要求", "text", "EI"))
        con.close()

    def test_suggest_from_dict_skips_ambiguous_digit_ocr(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute(dict_csv.CREATE_CANDIDATES_SQL if hasattr(dict_csv, "CREATE_CANDIDATES_SQL")
                    else """CREATE TABLE dict_csv_candidates (
                        candidate_id TEXT PRIMARY KEY, record_id TEXT, batch_id TEXT, field_name TEXT,
                        ocr_raw TEXT, ocr_raw_norm TEXT, truth TEXT, suggested_category TEXT,
                        status TEXT, evidence_json TEXT DEFAULT '{}', decision_source TEXT,
                        created_at TEXT, updated_at TEXT, reviewer TEXT, approved_at TEXT,
                        rejected_at TEXT, reject_reason TEXT, csv_backup_path TEXT,
                        selftest_result TEXT, note TEXT)""")
        con.execute("""INSERT INTO dict_csv_candidates
            (candidate_id,record_id,batch_id,field_name,ocr_raw,ocr_raw_norm,truth,suggested_category,status,created_at,updated_at)
            VALUES ('c1','r','b','加工要求','22','22','蓝PEMI','加工要求·实时新增','approved','','')""")
        self.assertEqual(dict_csv.suggest_from_dict(con, "22", "加工要求"), [])
        self.assertEqual(dict_csv.suggest_from_dict(con, "当122", "加工要求"), [])
        con.close()


if __name__ == "__main__":
    unittest.main()
