"""T4 tests: read-only OCR adapter producing ocr_evidence/v1 + `feedback recognize`."""
from __future__ import annotations

import io
import json
import shutil
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from test_feedback_engine import PROJECT_ROOT
from feedback_engine import cli
from feedback_engine.ingest import validate_evidence
from evidence.ocr_adapter import reusable_evidence, run_adapter

HARD = "加硬生产记录表"
DAILY = "加硬镀膜镜片检验日报表"
SUMMARY = "镀膜镜片检验日报表"


class _Res:
    def __init__(self, text, score):
        self.txts = [text]
        self.scores = [score]


class _Producer:
    """Callable handed to the OCR module as its recognizer; yields queued results."""

    def __init__(self):
        self.queue: list[tuple[str, float]] = []

    def __call__(self, img):
        text, score = self.queue.pop(0)
        return _Res(text, score)


class FakeMod:
    """Stand-in for production/加硬表识别/scripts/recognize.py."""

    COLS = ["订单编号", "新片投产"]
    NUM_COLS = ["新片投产"]
    PROFILES = {"B": {"cols": ["日期", "检验数量"]}}
    NUM_SET = {"B": {"检验数量"}}

    SCRIPTS = {
        # primary text, its score, then every per-view result (in call order)
        "order": {
            "text": "AB-1", "conf": 0.95, "agree": False, "num": None,
            "views": [("AB-1", .95), ("AB-1", .90), ("AB-1", .88),
                      ("AB-2", .70), ("AB-1", .91), ("AB-2", .60)],
        },
        "qty": {
            "text": "12", "conf": 0.9, "agree": True, "num": 12,
            "views": [("12", .9), ("12", .85), ("12", .8)],
        },
        "date": {
            "text": "2026-01-02", "conf": 0.95, "agree": True, "num": None,
            "views": [("2026-01-02", .95)] * 3,
        },
        "bad": {
            "text": "9O", "conf": 0.65, "agree": False, "num": None,
            "views": [("9O", .65), ("9O", .65), ("9O", .65),
                      ("90", .60), ("90", .60), ("90", .60)],
        },
    }

    def parse_number(self, s):
        return int(s) if isinstance(s, str) and s.isdigit() else None

    def imread_u(self, path):
        return SimpleNamespace(shape=(10, 20, 3))

    def cell_text(self, rec, crop):
        script = self.SCRIPTS[crop]
        inner = getattr(rec, "_inner", rec)
        inner.queue = list(script["views"])
        for _ in script["views"]:
            rec(None)
        return script["text"], script["conf"], script["agree"]

    def _cell(self, key):
        s = self.SCRIPTS[key]
        return {"text": s["text"], "conf": s["conf"], "agree": s["agree"], "num": s["num"]}

    def extract(self, path, rec, cats=None):
        producer = _Producer()
        order = self.cell_text(producer, "order")
        qty = self.cell_text(producer, "qty")
        c_order = self._cell("order")
        c_qty = self._cell("qty")
        c_order["text"], c_order["conf"], c_order["agree"] = order
        c_qty["text"], c_qty["conf"], c_qty["agree"] = qty
        return {"file": path, "rows": [{"row": 2, "cells": {"订单编号": c_order, "新片投产": c_qty}}]}

    def dr_extract(self, path, rec, use_anchors=True):
        producer = _Producer()
        date = self.cell_text(producer, "date")
        bad = self.cell_text(producer, "bad")
        c_date = self._cell("date")
        c_bad = self._cell("bad")
        c_date["text"], c_date["conf"], c_date["agree"] = date
        c_bad["text"], c_bad["conf"], c_bad["agree"] = bad
        return {"file": path, "rows": [{"row": 2, "cells": {"日期": c_date, "检验数量": c_bad}}]}

    def run(self, src, out):
        Path(out).mkdir(parents=True, exist_ok=True)
        Path(out, "fake_result.txt").write_text("fake ocr output", encoding="utf-8")
        self.extract(str(Path(src) / HARD / "a.jpg"), None, None)
        self.dr_extract(str(Path(src) / DAILY / "b.jpg"), None, True)


class T4AdapterTest(unittest.TestCase):
    def setUp(self):
        base = PROJECT_ROOT / "experiments" / "ocr_feedback"
        self.tmp = base / f"_tmp_t4_{uuid.uuid4().hex[:8]}"
        self.tmp.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = PROJECT_ROOT
        self.work = self.tmp.relative_to(PROJECT_ROOT).as_posix()
        self.src = self.tmp / "src"
        self.out = self.tmp / "out"
        for folder, name, data in (
            (HARD, "a.jpg", b"aaa"),
            (DAILY, "b.jpg", b"bbb"),
            (SUMMARY, "c.jpg", b"ccc"),
        ):
            (self.src / folder).mkdir(parents=True, exist_ok=True)
            (self.src / folder / name).write_bytes(data)
        self.src_rel = f"{self.work}/src"
        self.out_rel = f"{self.work}/out"
        self.ev_path = self.out / "ocr_evidence.json"

    def run_fake(self):
        return run_adapter(self.root, self.src, self.out, self.ev_path, mod=FakeMod())

    def test_01_evidence_contract_records_and_views(self):
        ev, metrics = self.run_fake()
        validate_evidence(ev, self.root)
        self.assertEqual(ev["schema"], "ocr_evidence/v1")
        self.assertEqual(ev["source_dir"], self.src_rel)
        self.assertEqual(ev["output_dir"], self.out_rel)
        self.assertEqual(metrics["images"], 3)
        self.assertEqual(metrics["records"], 4)
        self.assertTrue((self.out / "fake_result.txt").is_file())
        images = {Path(i["rel_path"]).name: i for i in ev["images"]}
        self.assertEqual(images["a.jpg"]["kind"], "hard")
        self.assertEqual(images["b.jpg"]["kind"], "daily")
        self.assertEqual(images["c.jpg"]["kind"], "summary")
        self.assertEqual((images["a.jpg"]["width"], images["a.jpg"]["height"]), (20, 10))

        recs = {r["field_name"]: r for r in ev["records"]}
        order = recs["订单编号"]
        self.assertEqual((order["grid_row"], order["grid_col"]), (2, 0))
        self.assertEqual(order["field_type"], "text")
        self.assertEqual(order["raw_ocr"], "AB-1")
        self.assertEqual(order["original_value"], "AB-1")
        self.assertIsNone(order["rule_value"])
        self.assertEqual(order["confidence"], 0.95)
        self.assertFalse(order["agree"])
        self.assertEqual(order["views_source"], "adapter")
        self.assertEqual([v["view"] for v in order["views"]],
                         ["view_0", "view_1", "view_2", "tight_0", "tight_1", "tight_2"])
        self.assertEqual([v["source"] for v in order["views"]],
                         ["normal", "normal", "normal", "tight", "tight", "tight"])
        self.assertEqual(order["views"][0], {"view": "view_0", "text": "AB-1", "num": None,
                                             "conf": 0.95, "source": "normal"})
        self.assertEqual(order["views"][3]["text"], "AB-2")
        self.assertEqual([f["code"] for f in order["business_rule_flags"]], ["OCR_VOTE_DISAGREE"])
        self.assertEqual(order["suggested_candidates"], [])

        qty = recs["新片投产"]
        self.assertEqual((qty["grid_row"], qty["grid_col"]), (2, 1))
        self.assertEqual(qty["field_type"], "number")
        self.assertEqual(qty["confidence"], 0.9)
        self.assertTrue(qty["agree"])
        self.assertEqual(len(qty["views"]), 3)
        self.assertEqual(qty["views"][0]["num"], 12)
        self.assertEqual(qty["business_rule_flags"], [])

        bad = recs["检验数量"]
        self.assertEqual((bad["grid_row"], bad["grid_col"]), (2, 1))
        self.assertEqual(bad["confidence"], 0.65)
        self.assertFalse(bad["agree"])
        self.assertEqual([f["code"] for f in bad["business_rule_flags"]],
                         ["OCR_VOTE_DISAGREE", "OCR_LOW_CONFIDENCE", "NUM_UNPARSEABLE"])
        self.assertIsNone(bad["views"][0]["num"])
        self.assertEqual(bad["views"][3]["text"], "90")
        self.assertEqual(bad["views"][3]["num"], 90)

        date = recs["日期"]
        self.assertEqual(date["raw_ocr"], "2026-01-02")
        self.assertEqual(len(date["views"]), 3)
        self.assertEqual(date["business_rule_flags"], [])

    def test_02_reusable_evidence_tracks_input_changes(self):
        ev, _ = self.run_fake()
        self.assertEqual(reusable_evidence(self.root, self.src, self.out, self.ev_path), ev)
        (self.src / HARD / "a.jpg").write_bytes(b"aaa-changed")
        self.assertIsNone(reusable_evidence(self.root, self.src, self.out, self.ev_path))
        self.ev_path.write_text("{broken", encoding="utf-8")
        self.assertIsNone(reusable_evidence(self.root, self.src, self.out, self.ev_path))

    def test_03_cli_recognize_reuse_force_and_ingest(self):
        calls = {"n": 0}

        def wrapped(root, src, out, evidence_path):
            calls["n"] += 1
            return run_adapter(root, src, out, evidence_path, mod=FakeMod())

        def run(*args):
            buf = io.StringIO()
            with mock.patch.object(cli, "run_adapter", side_effect=wrapped), redirect_stdout(buf):
                code = cli.main(["--root", str(self.root), "--store", str(self.tmp / "store"), *args])
            return code, json.loads(buf.getvalue())

        code, env = run("feedback", "recognize", "--src", self.src_rel, "--out", self.out_rel, "--no-ingest")
        self.assertEqual(code, 0, env)
        data = env["data"]
        self.assertEqual((data["images"], data["records"]), (3, 4))
        self.assertFalse(data["ingested"])
        self.assertFalse(data["reused"])
        self.assertEqual(calls["n"], 1)
        self.assertEqual(data["evidence"], f"{self.out_rel}/ocr_evidence.json")
        self.assertTrue(self.ev_path.is_file())

        code, env = run("feedback", "recognize", "--src", self.src_rel, "--out", self.out_rel, "--no-ingest")
        self.assertEqual(code, 0, env)
        self.assertTrue(env["data"]["reused"])
        self.assertEqual(calls["n"], 1)

        code, env = run("feedback", "recognize", "--src", self.src_rel, "--out", self.out_rel,
                        "--no-ingest", "--force")
        self.assertEqual(code, 0, env)
        self.assertFalse(env["data"]["reused"])
        self.assertEqual(calls["n"], 2)

        code, env = run("feedback", "recognize", "--src", self.src_rel, "--out", self.out_rel)
        self.assertEqual(code, 0, env)
        self.assertTrue(env["data"]["reused"])
        self.assertTrue(env["data"]["ingested"])
        self.assertEqual(calls["n"], 2)
        self.assertEqual(env["data"]["records_created"], 4)
        self.assertFalse(env["data"]["idempotent"])
        self.assertTrue(env["data"]["batch_id"])

        code, env = run("feedback", "recognize", "--src", self.src_rel, "--out", self.out_rel)
        self.assertEqual(code, 0, env)
        self.assertTrue(env["data"]["idempotent"])
        self.assertEqual(calls["n"], 2)


if __name__ == "__main__":
    unittest.main()
