"""识别区域规则 / 自动交付 / 本体归一 单元测试。"""

from __future__ import annotations

import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from feedback_engine import delivery, ontology, recognition_rules


def _make_con() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(
        """CREATE TABLE review_records (
            record_id TEXT PRIMARY KEY, batch_id TEXT, image_path TEXT,
            grid_row INTEGER, grid_col INTEGER, field_name TEXT, field_type TEXT,
            raw_ocr TEXT, final_value TEXT, suggested_candidates TEXT,
            business_rule_flags TEXT, review_status TEXT, crop_path TEXT
        )"""
    )
    con.execute(
        """CREATE TABLE review_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT, record_id TEXT,
            event_type TEXT, payload TEXT, actor TEXT, at TEXT
        )"""
    )
    con.execute("CREATE TABLE batches (batch_id TEXT PRIMARY KEY, source_dir TEXT)")
    return con


def _insert(con, rid, gr, gc, field, ftype, raw, final, status, crop=""):
    con.execute(
        """INSERT INTO review_records
           (record_id, batch_id, image_path, grid_row, grid_col, field_name, field_type,
            raw_ocr, final_value, suggested_candidates, business_rule_flags, review_status, crop_path)
           VALUES (?, 'b1', 'src.jpg', ?, ?, ?, ?, ?, ?, '[]', '[]', ?, ?)""",
        (rid, gr, gc, field, ftype, raw, final, status, crop),
    )


class RecognitionRulesTest(unittest.TestCase):
    def test_out_of_scope_stops_at_empty_anchor(self):
        rows = [
            {"grid_row": 1, "field_name": "订单编号", "final_value": "A1"},
            {"grid_row": 1, "field_name": "镜片种类", "final_value": "1.60"},
            {"grid_row": 2, "field_name": "订单编号", "final_value": "A2"},
            {"grid_row": 2, "field_name": "镜片种类", "final_value": "1.67"},
            {"grid_row": 3, "field_name": "订单编号", "final_value": "-"},
            {"grid_row": 3, "field_name": "镜片种类", "final_value": ""},
            {"grid_row": 4, "field_name": "加工要求", "final_value": "合计 1200"},
            {"grid_row": 5, "field_name": "数量", "final_value": "88"},
        ]
        out = recognition_rules.compute_out_of_scope_rows(rows)
        self.assertEqual(set(out.keys()), {3, 4, 5})
        self.assertIn("编号与品名同时为空", out[3])

    def test_column_grammars(self):
        self.assertIsNone(recognition_rules.validate_column_value("加工要求", "text", "EMI"))
        self.assertIsNone(recognition_rules.validate_column_value("加工要求", "text", "SH-HT"))
        self.assertIsNone(recognition_rules.validate_column_value("加工要求", "text", "蓝PEMI"))
        self.assertIn("数字", recognition_rules.validate_column_value("加工要求", "text", "22"))
        self.assertIsNone(recognition_rules.validate_column_value("质量", "number", "1.5"))
        self.assertIsNone(recognition_rules.validate_column_value("质量", "number", "-"))
        self.assertIn("x.5", recognition_rules.validate_column_value("质量", "number", "1.3"))

    def test_save_and_apply_to_batch(self):
        con = _make_con()
        _insert(con, "r1", 1, 1, "订单编号", "text", "A1", None, "pending")
        _insert(con, "r2", 2, 1, "订单编号", "text", "-", None, "pending")
        _insert(con, "r2b", 3, 1, "订单编号", "text", "NA", None, "pending")
        _insert(con, "r3", 2, 2, "加工要求", "text", "22", "EMI", "corrected")
        saved = recognition_rules.save_rules(con, {"stop_on_empty_anchor": False})
        self.assertFalse(saved["stop_on_empty_anchor"])
        self.assertEqual(recognition_rules.get_rules(con)["scope"], "row_and_below")
        recognition_rules.save_rules(con, {"stop_on_empty_anchor": True})
        res = recognition_rules.apply_to_batch(con, "b1")
        self.assertEqual(res["cancelled_records"], 2)
        self.assertEqual(con.execute("SELECT review_status FROM review_records WHERE record_id='r2'").fetchone()[0], "cancelled")
        # 已人工核对的记录不被规则取消
        self.assertEqual(con.execute("SELECT review_status FROM review_records WHERE record_id='r3'").fetchone()[0], "corrected")
        ev = con.execute("SELECT * FROM review_events WHERE record_id='r2'").fetchone()
        self.assertEqual(ev["event_type"], "cancelled")
        self.assertIn("outside_recognition_scope", con.execute("SELECT business_rule_flags FROM review_records WHERE record_id='r2'").fetchone()[0])
        con.close()

    def test_header_row_does_not_cancel_whole_batch(self):
        """表头行的值就是字段名（加工要求=「加工要求」…），不能当成空白锚点把全表判表外。"""
        rows = [
            {"grid_row": 1, "field_name": "加工要求", "final_value": "加工要求"},
            {"grid_row": 1, "field_name": "B", "final_value": "B"},
            {"grid_row": 1, "field_name": "C", "final_value": "C"},
            {"grid_row": 1, "field_name": "报废", "final_value": "报废"},
            {"grid_row": 2, "field_name": "订单编号", "final_value": "A1"},
            {"grid_row": 2, "field_name": "镜片种类", "final_value": "1.60"},
            {"grid_row": 2, "field_name": "加工要求", "final_value": "EMI"},
            {"grid_row": 3, "field_name": "订单编号", "final_value": "A2"},
            {"grid_row": 3, "field_name": "镜片种类", "final_value": "1.67"},
        ]
        self.assertEqual(recognition_rules.compute_out_of_scope_rows(rows), {})

    def test_batch_without_anchor_fields_is_not_all_out_of_scope(self):
        rows = [
            {"grid_row": 1, "field_name": "加工要求", "final_value": "EMI"},
            {"grid_row": 1, "field_name": "检验数量", "final_value": "175"},
            {"grid_row": 2, "field_name": "加工要求", "final_value": "PSH"},
            {"grid_row": 2, "field_name": "检验数量", "final_value": "109.5"},
        ]
        self.assertEqual(recognition_rules.compute_out_of_scope_rows(rows), {})

    def test_row_only_scope_does_not_cascade(self):
        rows = [
            {"grid_row": 1, "field_name": "订单编号", "final_value": "A1"},
            {"grid_row": 1, "field_name": "镜片种类", "final_value": "1.60"},
            {"grid_row": 2, "field_name": "订单编号", "final_value": "-"},
            {"grid_row": 2, "field_name": "镜片种类", "final_value": ""},
            {"grid_row": 3, "field_name": "订单编号", "final_value": "NA"},
            {"grid_row": 3, "field_name": "镜片种类", "final_value": "NA"},
            {"grid_row": 4, "field_name": "订单编号", "final_value": "A4"},
            {"grid_row": 4, "field_name": "镜片种类", "final_value": "1.67"},
        ]
        out = recognition_rules.compute_out_of_scope_rows(rows, dict(recognition_rules.DEFAULT_RULES, scope="row_only"))
        self.assertEqual(set(out.keys()), {2, 3})

    def test_single_blank_separator_row_is_not_a_stop(self):
        """表1 中间有一行全空（新片段/旋涂段之间的空行），后面还有正文行，不能判表外。"""
        rows = [
            {"grid_row": 1, "field_name": "订单编号", "final_value": "A1"},
            {"grid_row": 1, "field_name": "镜片种类", "final_value": "1.60"},
            {"grid_row": 2, "field_name": "订单编号", "final_value": "NA"},
            {"grid_row": 2, "field_name": "镜片种类", "final_value": "NA"},
            {"grid_row": 3, "field_name": "订单编号", "final_value": "A3"},
            {"grid_row": 3, "field_name": "镜片种类", "final_value": "1.67"},
        ]
        self.assertEqual(recognition_rules.compute_out_of_scope_rows(rows), {})

    def test_real_requirement_truth_values_pass(self):
        for v in ("防雾膜PSH-HT", "防雾膜", "蓝膜PSH", "SHHT蓝膜", "PSHHT 蓝膜", "PSHHT 防滑膜",
                  "PEMI  黄绿膜", "PSHHT 前蓝后绿", "特殊EMI", "PSHHT淘镜抗红外膜", "蓝PEMI"):
            self.assertIsNone(recognition_rules.validate_column_value("加工要求", "text", v), v)
        # 数字仍按歧义字形拦下
        self.assertIn("数字", recognition_rules.validate_column_value("加工要求", "text", "PSHHT/ T90"))


class TailSpanStatsTest(unittest.TestCase):
    """表尾跨格整表统计（用户 2026-12-31 约定）：不识别，按空值（NA 等价）处理。"""

    IMG_A = "p1.jpg"
    IMG_B = "p2.jpg"

    @staticmethod
    def _rec(img, gr, field, raw, final=None, status="pending"):
        return {"image_path": img, "grid_row": gr, "field_name": field,
                "raw_ocr": raw, "final_value": final if final is not None else raw,
                "review_status": status, "business_rule_flags": "[]"}

    def test_tail_span_rows_detected(self):
        """复刻真实坏例：行17 有工号 2E；行18/19 工号炉号全空、跨格大字碎片（防硝膜/346/58.5）。"""
        recs = [
            # 行16/17：真实数据行（工号/炉号已填）
            self._rec(self.IMG_A, 16, "镀膜工号", "9e"),
            self._rec(self.IMG_A, 16, "炉号", "6"),
            self._rec(self.IMG_A, 16, "检验数量", "50"),
            self._rec(self.IMG_A, 17, "镀膜工号", "2E"),
            self._rec(self.IMG_A, 17, "炉号", "4"),
            self._rec(self.IMG_A, 17, "检验数量", "24"),
            self._rec(self.IMG_A, 17, "A", "20.5"),
            # 行18/19：表尾跨格大字（7缸/58.5、7缸/62.5 跨格碎片）
            self._rec(self.IMG_A, 18, "镀膜工号", "_"),
            self._rec(self.IMG_A, 18, "炉号", "_"),
            self._rec(self.IMG_A, 18, "订单编号", "防硝膜"),
            self._rec(self.IMG_A, 18, "镜片种类", "346"),
            self._rec(self.IMG_A, 18, "A", "05"),
            self._rec(self.IMG_A, 18, "B", "58.5"),
            self._rec(self.IMG_A, 19, "镀膜工号", "_"),
            self._rec(self.IMG_A, 19, "炉号", "_"),
            self._rec(self.IMG_A, 19, "订单编号", "+1010"),
            self._rec(self.IMG_A, 19, "镜片种类", "5"),
            self._rec(self.IMG_A, 19, "A", "1"),
            self._rec(self.IMG_A, 19, "B", "02.5"),
        ]
        out = recognition_rules.compute_tail_span_stats_rows(recs)
        self.assertEqual(set(out.keys()), {(self.IMG_A, 18), (self.IMG_A, 19)})
        self.assertIn("不识别", out[(self.IMG_A, 18)])

    def test_real_row_without_gonghao_protected_by_qty(self):
        """表尾区漏填工号但有检验数量的行是真实数据行，不判统计。"""
        recs = [
            self._rec(self.IMG_A, 17, "镀膜工号", "2E"),
            self._rec(self.IMG_A, 17, "检验数量", "24"),
            self._rec(self.IMG_A, 18, "检验数量", "110"),
            self._rec(self.IMG_A, 18, "A", "19"),
        ]
        self.assertEqual(recognition_rules.compute_tail_span_stats_rows(recs), {})

    def test_image_without_any_gonghao_skipped(self):
        """整图从未填过工号/炉号（无基线），不判表尾统计。"""
        recs = [
            self._rec(self.IMG_A, 13, "订单编号", "kc9-15670"),
            self._rec(self.IMG_A, 13, "检验数量", "110"),
            self._rec(self.IMG_A, 14, "B", "58.5"),
        ]
        self.assertEqual(recognition_rules.compute_tail_span_stats_rows(recs), {})

    def test_multi_image_independent_baseline(self):
        """多图批次按图独立定基线：p2 图 14 行有工号，p1 图不受影响。"""
        recs = [
            self._rec(self.IMG_A, 17, "镀膜工号", "2E"),
            self._rec(self.IMG_A, 17, "检验数量", "24"),
            self._rec(self.IMG_B, 13, "镀膜工号", "12B"),
            self._rec(self.IMG_B, 14, "镀膜工号", "_"),
            self._rec(self.IMG_B, 14, "炉号", "_"),
            self._rec(self.IMG_B, 14, "B", "58.5"),
        ]
        out = recognition_rules.compute_tail_span_stats_rows(recs)
        self.assertEqual(set(out.keys()), {(self.IMG_B, 14)})

    def test_apply_to_batch_cancels_tail_span_rows(self):
        con = _make_con()
        # 真实行 + 表尾跨格统计行（含用户已标注 NA 的 decided 格，不应被触碰）
        rows = [
            ("r16a", 16, 0, "镀膜工号", "2E", "2E", "pending"),
            ("r16q", 16, 5, "检验数量", "24", "24", "pending"),
            ("r18g", 18, 0, "镀膜工号", "_", "_", "pending"),
            ("r18l", 18, 1, "炉号", "_", "_", "pending"),
            ("r18o", 18, 2, "订单编号", "防硝膜", "防硝膜", "pending"),
            ("r18a", 18, 6, "A", "05", "NA", "corrected"),
            ("r18b", 18, 7, "B", "58.5", "58.5", "pending"),
        ]
        for rid, gr, gc, field, raw, final, status in rows:
            con.execute(
                """INSERT INTO review_records
                   (record_id, batch_id, image_path, grid_row, grid_col, field_name, field_type,
                    raw_ocr, final_value, suggested_candidates, business_rule_flags, review_status, crop_path)
                   VALUES (?, 'b1', 'p1.jpg', ?, ?, ?, 'number', ?, ?, '[]', '[]', ?, '')""",
                (rid, gr, gc, field, raw, final, status),
            )
        res = recognition_rules.apply_to_batch(con, "b1")
        self.assertEqual(res["tail_span_rows"], 1)
        # 表尾统计行的 pending 格全部取消并打 tail_span_stats 标记
        for rid in ("r18g", "r18l", "r18o", "r18b"):
            row = con.execute("SELECT review_status, business_rule_flags FROM review_records WHERE record_id=?", (rid,)).fetchone()
            self.assertEqual(row["review_status"], "cancelled", rid)
            self.assertIn("tail_span_stats", row["business_rule_flags"], rid)
        # 用户已标注的 NA 格（corrected）与真实数据行不受影响
        self.assertEqual(con.execute("SELECT review_status FROM review_records WHERE record_id='r18a'").fetchone()[0], "corrected")
        self.assertEqual(con.execute("SELECT review_status FROM review_records WHERE record_id='r16a'").fetchone()[0], "pending")
        ev = con.execute("SELECT payload FROM review_events WHERE record_id='r18b' AND event_type='cancelled'").fetchone()
        self.assertIn("tail_span_stats", ev["payload"])
        con.close()


class DeliveryTest(unittest.TestCase):
    def test_sync_batch_and_training(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "runs" / "corpus" / "b1"
            src.mkdir(parents=True)
            (src / "r1.jpg").write_bytes(b"fake-jpg")
            con = _make_con()
            _insert(con, "r1", 1, 1, "加工要求", "text", "22", "EMI", "corrected",
                    crop="runs/corpus/b1/r1.jpg")
            ontology.ensure_tables(con)
            con.execute("INSERT INTO record_canonical VALUES('r1','EMI','manual','2026-12-27')")

            info = delivery.sync_batch(con, root, "b1")
            self.assertEqual(info["rows"], 1)
            self.assertEqual(info["labeled_crops"], 1)
            labeled = root / "runs" / "labeled" / "EMI" / "r1.jpg"
            self.assertTrue(labeled.is_file())
            # 源图文件名未动
            self.assertTrue((src / "r1.jpg").is_file())
            with open(root / info["csv"], encoding="utf-8-sig", newline="") as f:
                row = list(csv.reader(f))[1]
            self.assertEqual(row[3], "EMI")
            self.assertEqual(row[4], "EMI")
            self.assertIn("runs/labeled/EMI/r1.jpg", row[6])

            tr = delivery.sync_training(con, root)
            self.assertEqual(tr["samples"], 1)
            gt = (root / tr["rec_gt"]).read_text(encoding="utf-8").strip()
            self.assertEqual(gt, "runs/corpus/b1/r1.jpg\tEMI")
            glyph = root / "runs" / "training" / "加工要求" / "字形字典.csv"
            self.assertTrue(glyph.is_file())
            with open(glyph, encoding="utf-8-sig", newline="") as f:
                items = list(csv.DictReader(f))
            self.assertTrue(any(i["可能字形"] == "22" for i in items))
            self.assertTrue(any(i["可能字形"] == "EMI" for i in items))
            self.assertEqual(delivery.safe_dirname("a/b:c"), "a_b_c")
            con.close()

    def test_regrade_removes_stale_labeled_crop(self):
        """改判真值后，旧真值目录下的归档裁图要删掉；改成空值也一样。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "runs" / "corpus" / "b1"
            src.mkdir(parents=True)
            (src / "r1.jpg").write_bytes(b"fake-jpg")
            con = _make_con()
            _insert(con, "r1", 1, 1, "加工要求", "text", "22", "EMI", "corrected",
                    crop="runs/corpus/b1/r1.jpg")
            delivery.sync_batch(con, root, "b1")
            old = root / "runs" / "labeled" / "EMI" / "r1.jpg"
            self.assertTrue(old.is_file())

            con.execute("UPDATE review_records SET final_value='PSH' WHERE record_id='r1'")
            delivery.sync_batch(con, root, "b1")
            self.assertFalse(old.exists())
            new = root / "runs" / "labeled" / "PSH" / "r1.jpg"
            self.assertTrue(new.is_file())

            con.execute("UPDATE review_records SET final_value='NA' WHERE record_id='r1'")
            delivery.sync_batch(con, root, "b1")
            self.assertFalse(new.exists())
            con.close()

    def test_case_colliding_truths_get_distinct_label_dirs(self):
        """Windows 大小写不敏感：KC 与 kc 两个复核值不能共用同一归档目录，也不能互相删文件。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "runs" / "corpus" / "b1"
            src.mkdir(parents=True)
            (src / "r1.jpg").write_bytes(b"a")
            (src / "r2.jpg").write_bytes(b"b")
            con = _make_con()
            _insert(con, "r1", 1, 1, "订单编号", "text", "x", "KC", "confirmed", crop="runs/corpus/b1/r1.jpg")
            _insert(con, "r2", 1, 2, "订单编号", "text", "y", "kc", "corrected", crop="runs/corpus/b1/r2.jpg")
            delivery.sync_batch(con, root, "b1")
            dm = delivery.label_dir_map(con)
            self.assertNotEqual(dm["KC"].lower(), dm["kc"].lower())
            self.assertTrue((root / "runs" / "labeled" / dm["KC"] / "r1.jpg").is_file())
            self.assertTrue((root / "runs" / "labeled" / dm["kc"] / "r2.jpg").is_file())
            # 再同步一次：两个文件都还在（stale 清理不能误删）
            delivery.sync_batch(con, root, "b1")
            self.assertTrue((root / "runs" / "labeled" / dm["KC"] / "r1.jpg").is_file())
            self.assertTrue((root / "runs" / "labeled" / dm["kc"] / "r2.jpg").is_file())
            con.close()


class OntologyTest(unittest.TestCase):
    def test_init_and_merge_keep_human_literal(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prod = root / ontology.PROD_CSV_REL
            prod.parent.mkdir(parents=True)
            prod.write_text("规范值,说明\n1.60MR-8非,标准\nEMI,标准\n", encoding="utf-8-sig")
            con = _make_con()
            _insert(con, "r1", 1, 1, "镜片种类", "text", "1.602-8非", "1.602-8非", "corrected")
            _insert(con, "r2", 1, 2, "镜片种类", "text", "1.60MR-8非", "1.60MR-8非", "confirmed")
            init = ontology.init_exact_from_production_dict(con, root)
            self.assertEqual(init["initialized"], 1)
            g = ontology.groups(con, root, "镜片种类")
            self.assertEqual(len(g["groups"]["镜片种类"]), 2)
            self.assertEqual(g["standards"], ["1.60MR-8非", "EMI"])
            res = ontology.merge(con, "镜片种类", ["1.602-8非", "1.60MR-8非"], "1.60MR-8非")
            self.assertEqual(res["affected_records"], 2)
            self.assertEqual(con.execute("SELECT canonical_value FROM record_canonical WHERE record_id='r1'").fetchone()[0], "1.60MR-8非")
            # 复核字面值（训练 label）未被改写
            self.assertEqual(con.execute("SELECT final_value FROM review_records WHERE record_id='r1'").fetchone()[0], "1.602-8非")
            con.close()


if __name__ == "__main__":
    unittest.main()
