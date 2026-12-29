"""训练任务管理（train_jobs）基础测试：数据集概览要排除已软删除批次。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from feedback_engine import train_jobs


class TrainJobsOverviewTest(unittest.TestCase):
    def test_overview_excludes_deleted_batches(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tr = root / "runs" / "training"
            tr.mkdir(parents=True)
            (tr / "rec_gt.txt").write_text("a.jpg\tEMI\nb.jpg\tPSH\n", encoding="utf-8")
            d = tr / "加工要求"
            d.mkdir()
            (d / "字形字典.csv").write_text("x", encoding="utf-8")
            con = sqlite3.connect(":memory:")
            con.row_factory = sqlite3.Row
            con.execute("CREATE TABLE batches (batch_id TEXT, deleted_at TEXT)")
            con.execute("CREATE TABLE review_records (record_id TEXT, batch_id TEXT, field_name TEXT, "
                        "review_status TEXT, final_value TEXT)")
            con.execute("INSERT INTO batches VALUES ('b1', NULL)")
            con.execute("INSERT INTO batches VALUES ('b2', '2026-12-28T02:46:00+00:00')")
            con.execute("INSERT INTO review_records VALUES ('r1', 'b1', '加工要求', 'confirmed', 'EMI')")
            con.execute("INSERT INTO review_records VALUES ('r2', 'b2', '加工要求', 'confirmed', 'PSH')")
            ov = train_jobs.dataset_overview(con, root)
            self.assertEqual(ov["samples"], 2)
            self.assertEqual(ov["fields"], 1)
            self.assertEqual(ov["deleted_excluded"], 1)
            self.assertEqual(ov["by_field"], {"加工要求": 1})
            self.assertEqual(train_jobs.list_jobs(root), [])
            con.close()


class TrainJobsAdviceTest(unittest.TestCase):
    def test_best_acc_from_log_and_advice(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            lp = Path(td) / "log.txt"
            lp.write_text("[x] ppocr INFO: best metric, acc: 0.5312499, is_float16: False\n", encoding="utf-8")
            acc = train_jobs._best_acc_from_log(lp)
            self.assertAlmostEqual(acc, 0.5312499, places=5)
            adv = train_jobs._advice_for(acc, {"epochs": 30, "lr": 0.0005}, 943)
            self.assertTrue(adv and "偏低" in adv["text"])
            self.assertEqual(adv["params"]["epochs"], 60)
            self.assertEqual(adv["params"]["lr"], 0.001)
            # 高精度：不建议再训
            adv2 = train_jobs._advice_for(0.95, {"epochs": 30}, 943)
            self.assertEqual(adv2["params"], {})


if __name__ == "__main__":
    unittest.main()
