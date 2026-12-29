"""golden 整表标注安全化 + 记忆来源过滤的单测。

2026-12-24 核验结论：同一张照片（sha256 一致）的人工核对真值与 golden 自动标注
有 77/105 格不一致（golden 表与照片系统性行列错位）。因此：
1. golden 标注只能写候选，不能落 final_value（whole_table.write_golden_candidate）；
2. golden 来源的标注不得进入纠错记忆 / 少样本 / 训练导出（memory._decided_rows）。
"""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from pathlib import Path

FEEDBACK_DIR = Path(__file__).resolve().parents[1]
if str(FEEDBACK_DIR) not in sys.path:
    sys.path.insert(0, str(FEEDBACK_DIR))

from feedback_engine import memory as memory_mod  # noqa: E402
from feedback_engine import whole_table  # noqa: E402
from feedback_engine.db import initialize  # noqa: E402


class _Base(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        initialize(self.con)
        self.con.execute(
            """INSERT INTO batches(batch_id, evidence_sha256, source_dir, output_dir, evidence_schema, created_at)
               VALUES('b_g', 'hash_g', 'r', 'o', 'ocr_evidence/v1', '2026-12-24T00:00:00+08:00')"""
        )
        self.con.execute(
            """INSERT INTO images(image_id, batch_id, rel_path, sha256, kind)
               VALUES('img_g', 'b_g', 'r/a.jpg', 'sha', 'hard')"""
        )

    def tearDown(self):
        self.con.close()

    def _add_record(self, rid, row, col, field, ftype, raw, final=None, status="pending",
                    correction_type="none", decision_seq=0, reviewed_at=None):
        self.con.execute(
            """INSERT INTO review_records(
                 record_id, batch_id, image_id, image_path, grid_row, grid_col, field_name, field_type,
                 raw_ocr, original_value, final_value, review_status, correction_type,
                 created_at, reviewed_at, decision_seq, content_sha256)
               VALUES(?, 'b_g', 'img_g', 'r/a.jpg', ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      '2026-12-24T00:00:00+08:00', ?, ?, ?)""",
            (rid, row, col, field, ftype, raw, raw, final, status, correction_type,
             reviewed_at, decision_seq, f"c_{rid}"),
        )

    def _add_correction(self, rid, seq, candidate_source, action="adopt_candidate"):
        self.con.execute(
            """INSERT INTO correction_records(
                 correction_id, record_id, decision_seq, raw_ocr, previous_value, corrected_value,
                 field_name, image_path, reviewer, timestamp, action, candidate_source, is_supersede)
               VALUES(?, ?, ?, 'x', 'x', 'y', '订单编号', 'r/a.jpg', 'tester',
                      '2026-12-24T00:00:00+08:00', ?, ?, 0)""",
            (f"cr_{rid}_{seq}", rid, seq, action, candidate_source),
        )


class TestGoldenCandidateOnly(_Base):
    def test_golden_writes_candidate_only(self):
        self._add_record("rr_1", 1, 0, "订单编号", "text", "CF", None, "pending")
        res = whole_table.write_golden_candidate(
            self.con, "rr_1", "订单要", "golden:11月.xlsx/29/第130行", sig_match=False
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "candidate_only")
        row = self.con.execute(
            "SELECT review_status, final_value, suggested_candidates FROM review_records WHERE record_id='rr_1'"
        ).fetchone()
        # 状态与真值都不变
        self.assertEqual(row["review_status"], "pending")
        self.assertIsNone(row["final_value"])
        cands = json.loads(row["suggested_candidates"])
        self.assertEqual(len(cands), 1)
        self.assertTrue(cands[0]["source"].startswith("golden:"))
        self.assertEqual(cands[0]["value"], "订单要")
        self.assertFalse(cands[0]["sig_match"])

    def test_golden_candidate_replaced_not_duplicated(self):
        self._add_record("rr_1", 1, 0, "订单编号", "text", "CF", None, "pending")
        ref = "golden:11月.xlsx/29/第130行"
        whole_table.write_golden_candidate(self.con, "rr_1", "订单要", ref)
        whole_table.write_golden_candidate(self.con, "rr_1", "EW", ref)
        cands = json.loads(
            self.con.execute(
                "SELECT suggested_candidates FROM review_records WHERE record_id='rr_1'"
            ).fetchone()["suggested_candidates"]
        )
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["value"], "EW")

    def test_missing_record_raises(self):
        with self.assertRaises(Exception):
            whole_table.write_golden_candidate(self.con, "rr_missing", "x", "golden:a/b/第1行")


class TestMemoryExcludesGoldenSource(_Base):
    def test_golden_source_not_in_memory(self):
        self._add_record("rr_g", 1, 0, "订单编号", "text", "CF", "订单要", "corrected",
                         "adopt_candidate", 1, "2026-12-24T00:01:00+08:00")
        self._add_correction("rr_g", 1, "golden:11月加硬生产记录表.xlsx/29/第130行")
        # golden 来源：不得进入纠错记忆
        self.assertEqual(len(memory_mod.exact_memory_map(self.con)), 0)

    def test_manual_source_in_memory(self):
        self._add_record("rr_m", 2, 0, "订单编号", "text", "CF", "订单要", "corrected",
                         "manual_input", 1, "2026-12-24T00:01:00+08:00")
        self._add_correction("rr_m", 1, None)
        mem = memory_mod.exact_memory_map(self.con)
        self.assertEqual(len(mem), 1)
        self.assertEqual(mem[("订单编号", "cf")]["truth"], "订单要")

    def test_blocklist_record_excluded(self):
        self._add_record("rr_b", 3, 0, "订单编号", "text", "CF", "订单要", "corrected",
                         "manual_input", 1, "2026-12-24T00:01:00+08:00")
        self._add_correction("rr_b", 1, None)
        self.con.execute(
            "INSERT INTO memory_blocklist(record_id, reason, created_at) VALUES('rr_b','misaligned','2026-12-24')"
        )
        self.assertEqual(len(memory_mod.exact_memory_map(self.con)), 0)


class TestGoldenSignatureAlignment(_Base):
    def test_signature_uses_raw_ocr_when_final_value_missing(self):
        # pending 记录 final_value 为空，签名应回落到 raw_ocr
        self._add_record("rr_a", 1, 3, "新片投产", "number", "880", None, "pending")
        self._add_record("rr_b", 1, 6, "返工投产", "number", "0", None, "pending")
        self._add_record("rr_c", 2, 3, "新片投产", "number", "501", None, "pending")
        self._add_record("rr_d", 2, 6, "返工投产", "number", "0", None, "pending")
        golden = {
            "xlsx_name": "11月加硬生产记录表.xlsx",
            "sheet": "29",
            "group": "E",
            "colmap": {"新片投产": 6, "返工投产": 7},
            "rows": [
                {"golden_row": 130, "新片投产": "880", "返工投产": 0, "_sig": ("880", "0")},
                {"golden_row": 131, "新片投产": "501", "返工投产": 0, "_sig": ("501", "0")},
            ],
        }
        plan = whole_table.build_plan(self.con, "b_g", golden)
        mapping = plan["mapping"]
        by_golden_row = {m["golden_row"]: m for m in mapping}
        self.assertEqual(by_golden_row[130]["grid_row"], 1)
        self.assertEqual(by_golden_row[131]["grid_row"], 2)
        self.assertTrue(by_golden_row[130]["sig_match"])
        self.assertEqual(by_golden_row[130]["alignment"], "signature")
        self.assertTrue(by_golden_row[130]["applyable"])


class TestStrictAlignmentNoPositionalFallback(_Base):
    def _golden(self, rows):
        return {
            "xlsx_name": "test.xlsx", "sheet": "29", "group": "E",
            "colmap": {"新片投产": 6, "返工投产": 7},
            "rows": rows,
        }

    def test_unmatched_golden_row_is_blocked_not_positional(self):
        self._add_record("rr_a", 1, 3, "新片投产", "number", "880", None, "pending")
        self._add_record("rr_b", 1, 6, "返工投产", "number", "0", None, "pending")
        golden = self._golden([
            {"golden_row": 130, "新片投产": "999", "返工投产": 0, "_sig": ("999", "0")},
        ])
        plan = whole_table.build_plan(self.con, "b_g", golden)
        m = plan["mapping"][0]
        self.assertIsNone(m["grid_row"])
        self.assertEqual(m["alignment"], "unaligned")
        self.assertFalse(m["applyable"])
        self.assertEqual(plan["ready_count"], 0)
        self.assertEqual(plan["blocked_count"], 1)

    def test_anchor_gap_is_candidate_only(self):
        for row, sig in ((1, "880"), (2, "501"), (3, "660")):
            self._add_record(f"rr_{row}a", row, 3, "新片投产", "number", sig, None, "pending")
            self._add_record(f"rr_{row}b", row, 6, "返工投产", "number", "0", None, "pending")
        golden = self._golden([
            {"golden_row": 130, "新片投产": "880", "返工投产": 0, "_sig": ("880", "0")},
            {"golden_row": 131, "新片投产": "777", "返工投产": 0, "_sig": ("777", "0")},
            {"golden_row": 132, "新片投产": "660", "返工投产": 0, "_sig": ("660", "0")},
        ])
        plan = whole_table.build_plan(self.con, "b_g", golden)
        by_golden = {m["golden_row"]: m for m in plan["mapping"]}
        self.assertEqual(by_golden[130]["alignment"], "signature")
        self.assertEqual(by_golden[131]["alignment"], "anchor")
        self.assertFalse(by_golden[131]["applyable"])
        self.assertEqual(by_golden[132]["alignment"], "signature")
        self.assertEqual(plan["signature_rows"], 2)
        self.assertEqual(plan["anchor_rows"], 1)

    def test_duplicate_signature_row_is_blocked(self):
        self._add_record("rr_a", 1, 3, "新片投产", "number", "880", None, "pending")
        self._add_record("rr_b", 1, 6, "返工投产", "number", "0", None, "pending")
        golden = self._golden([
            {"golden_row": 130, "新片投产": "880", "返工投产": 0, "_sig": ("880", "0")},
            {"golden_row": 131, "新片投产": "880", "返工投产": 0, "_sig": ("880", "0")},
        ])
        plan = whole_table.build_plan(self.con, "b_g", golden)
        self.assertEqual(sum(1 for m in plan["mapping"] if m["applyable"]), 1)
        self.assertEqual(sum(1 for m in plan["mapping"] if m["alignment"] == "unaligned"), 1)
        self.assertEqual(plan["ready_count"], 2)
        self.assertEqual(plan["blocked_count"], 1)


if __name__ == "__main__":
    unittest.main()
