"""效果指标（记忆命中率 / 核对前预填准确率）单元测试。"""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from pathlib import Path

FEEDBACK_DIR = Path(__file__).resolve().parents[1]
if str(FEEDBACK_DIR) not in sys.path:
    sys.path.insert(0, str(FEEDBACK_DIR))

from feedback_engine import accuracy as acc  # noqa: E402
from feedback_engine.db import initialize  # noqa: E402


class TestAccuracyHelpers(unittest.TestCase):
    def test_canonical_empty_and_number(self):
        self.assertEqual(acc._canonical("NA", "text"), "")
        self.assertEqual(acc._canonical(" - ", "number"), "")
        self.assertEqual(acc._canonical("1.0", "number"), "num:1.0")
        self.assertEqual(acc._canonical("1", "number"), "num:1.0")
        self.assertEqual(acc._canonical("1.5", "number"), "num:1.5")
        self.assertEqual(acc._canonical(" CF ", "text"), "str:cf")

    def test_number_rule_suggestion(self):
        self.assertEqual(acc._number_rule_suggestion("1.", "number"), "1.5")
        self.assertEqual(acc._number_rule_suggestion("12..", "number"), "12.5")
        self.assertEqual(acc._number_rule_suggestion("0.", "number"), "0.5")
        self.assertEqual(acc._number_rule_suggestion(".", "number"), "0.5")
        self.assertIsNone(acc._number_rule_suggestion("1.", "text"))
        self.assertIsNone(acc._number_rule_suggestion("12", "number"))

    def test_prefill_priority_and_text_numeric_filter(self):
        cands = [
            {"source": "vlm:glm", "value": "VLM"},
            {"source": "memory:人工纠错记忆", "value": "MEM"},
        ]
        row = {"field_type": "text", "raw_ocr": "RAW"}
        self.assertEqual(acc._prefill(row, cands), ("MEM", "memory"))
        # VLM / golden 候选不自动预填（只作参考 chip），回落到 raw_ocr
        self.assertEqual(acc._prefill(row, cands[:1]), ("RAW", "raw_ocr"))
        self.assertEqual(
            acc._prefill(row, [{"source": "golden:11月.xlsx/29/第130行", "value": "GOLD"}]),
            ("RAW", "raw_ocr"),
        )
        # 其它来源候选仍可自动预填
        self.assertEqual(acc._prefill(row, [{"source": "dict:approved", "value": "DICT"}]), ("DICT", "dict"))
        # 文本格的纯数字候选应跳过，回落 raw_ocr
        self.assertEqual(acc._prefill(row, [{"source": "vlm:x", "value": "1157"}]), ("RAW", "raw_ocr"))
        # 数字格整数尾点走数字规则
        self.assertEqual(acc._prefill({"field_type": "number", "raw_ocr": "1."}, []), ("1.5", "number_rule"))


class TestAccuracyStats(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        initialize(self.con)
        self.con.execute(
            """INSERT INTO batches(batch_id, evidence_sha256, source_dir, output_dir, evidence_schema, created_at)
               VALUES('b_test', 'hash1', 'r', 'o', 'ocr_evidence/v1', '2026-12-24T00:00:00+08:00')"""
        )
        self.con.execute(
            """INSERT INTO images(image_id, batch_id, rel_path, sha256, kind)
               VALUES('img_1', 'b_test', 'r/a.jpg', 'sha_img', 'hard')"""
        )

    def tearDown(self):
        self.con.close()

    def _add(self, rid, field, ftype, raw, truth, status="confirmed", cands=None):
        self._seq = getattr(self, "_seq", 0) + 1
        self.con.execute(
            """INSERT INTO review_records(
                 record_id, batch_id, image_id, image_path, grid_row, field_name, field_type, raw_ocr,
                 original_value, final_value, review_status, suggested_candidates,
                 created_at, reviewed_at, decision_seq, content_sha256, correction_type)
               VALUES(?, 'b_test', 'img_1', 'r/a.jpg', ?, ?, ?, ?, ?, ?, ?, ?,
                      '2026-12-24T00:00:00+08:00', '2026-12-24T00:01:00+08:00', 1, ?, ?)""",
            (
                rid, self._seq, field, ftype, raw, raw, truth, status,
                json.dumps(cands or [], ensure_ascii=False), f"c_{rid}",
                "manual_input" if status == "corrected" else "none",
            ),
        )

    def test_metrics_and_blocklist_exclusion(self):
        # 1) OCR 正确，无候选
        self._add("r1", "订单编号", "text", "EW-480", "EW-480")
        # 2) 人工纠错：OCR CF → 订单要，带 correct memory 候选（命中）
        self._add("r2", "订单编号", "text", "CF", "订单要", "corrected",
                  [{"source": "memory:人工纠错记忆", "value": "订单要"}])
        # 3) 人工纠错但 VLM 候选错误（拉低预填准确率）
        self._add("r3", "旋涂", "number", "84", "144.5", "corrected",
                  [{"source": "vlm:glm", "value": "84.5"}])
        # 4) 数字规则命中：1. → 1.5
        self._add("r4", "加硬合格", "number", "1.", "1.5", "corrected")
        # 5) 被隔离的错位批次记录，不应计入统计
        self._add("r5", "订单编号", "text", "1157", "1963", "corrected",
                  [{"source": "memory:人工纠错记忆", "value": "1963"}])
        self.con.execute(
            "INSERT INTO memory_blocklist(record_id, reason, created_at) VALUES('r5', 'misaligned', '2026-12-24')"
        )
        # 6) pending 记录，一条命中精确纠错记忆
        self.con.execute(
            """INSERT INTO review_records(
                 record_id, batch_id, image_id, image_path, field_name, field_type, raw_ocr,
                 original_value, final_value, review_status, suggested_candidates,
                 created_at, content_sha256)
               VALUES('r6', 'b_test', 'img_1', 'r/a.jpg', '订单编号', 'text', 'CF',
                      'CF', NULL, 'pending', '[]', '2026-12-24T00:00:00+08:00', 'c_r6')"""
        )

        d = acc.accuracy_stats(self.con, Path("."))
        self.assertEqual(d["scope"]["decided_records"], 4)
        self.assertEqual(d["scope"]["blocked_records"], 1)
        # raw_ocr 命中 r1（1/4 = 25%）
        self.assertEqual(d["overall"]["raw_ocr"]["hit"], 1)
        self.assertEqual(d["overall"]["raw_ocr"]["accuracy"], 25.0)
        # prefill 命中 r1/r2/r4（3/4 = 75%），净增益 +50pp
        self.assertEqual(d["overall"]["prefill"]["hit"], 3)
        self.assertEqual(d["overall"]["prefill"]["accuracy"], 75.0)
        self.assertEqual(d["overall"]["gain"], 50.0)
        self.assertEqual(d["overall"]["corrected"], 3)
        # 记忆候选 1 条且命中；pending 1 条命中记忆 → 覆盖率 100%
        self.assertEqual(d["memory"]["decided_with_memory"], 1)
        self.assertEqual(d["memory"]["decided_memory_hit"], 1)
        self.assertEqual(d["memory"]["hit_rate"], 100.0)
        self.assertEqual(d["memory"]["pending_total"], 1)
        self.assertEqual(d["memory"]["pending_matched"], 1)
        self.assertEqual(d["memory"]["coverage"], 100.0)
        # VLM 候选 1 条未命中
        self.assertEqual(d["vlm"]["decided_with_vlm"], 1)
        self.assertEqual(d["vlm"]["hit_rate"], 0.0)
        self.assertEqual(d["overall"]["prefill_by_source"]["number_rule"]["accuracy"], 100.0)
        self.assertIn("订单编号", d["by_field"])

    def test_batch_filter(self):
        self._add("r1", "订单编号", "text", "CF", "CF")
        d = acc.accuracy_stats(self.con, Path("."), batch_id="b_other")
        self.assertEqual(d["scope"]["decided_records"], 0)
        self.assertIsNone(d["overall"]["prefill"]["accuracy"])


if __name__ == "__main__":
    unittest.main()
