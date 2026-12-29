"""Unit tests for the Phase-2 GLM VLM second-opinion integration.

Standard library only; no network calls, no OCR runs.
Run from experiments/ocr_feedback:
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

FEEDBACK_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = FEEDBACK_DIR.parents[1]
if str(FEEDBACK_DIR) not in sys.path:
    sys.path.insert(0, str(FEEDBACK_DIR))

from feedback_engine import vlm as vlm_mod  # noqa: E402
from feedback_engine.db import initialize, open_db  # noqa: E402
from feedback_engine.errors import FeedbackError  # noqa: E402
from feedback_engine.ingest import ingest_evidence  # noqa: E402
from feedback_engine.review import decide, list_records  # noqa: E402
from feedback_engine.vlm_client import extract_json_object  # noqa: E402

FIXTURE = FEEDBACK_DIR / "evidence" / "fixtures" / "ocr_evidence_1127.json"


class _FakeMod:
    @staticmethod
    def parse_number(s):
        s = s.replace("O", "0").replace("o", "0")
        try:
            return float(s)
        except ValueError:
            return None

    @staticmethod
    def fmt(v):
        f = float(v)
        return int(f) if abs(f - round(f)) < 1e-9 else round(f, 1)


class _FakeGrids:
    """Replaces _GridCache: returns a tiny JPEG-ish payload with a fixed bbox."""

    def __init__(self, root):
        self.root = root

    def mod(self):
        return _FakeMod()

    def crop(self, rel_path, kind, grid_row, grid_col, bbox_override=None):
        return b"\xff\xd8\xff\xd9", bbox_override or [10, 20, 30, 40], None


class TestVlmClient(unittest.TestCase):
    def test_extract_json_plain(self):
        self.assertEqual(extract_json_object('{"a": "1"}'), {"a": "1"})

    def test_extract_json_with_fence_and_prose(self):
        text = '```json\n{"订单编号": "X-1"}\n```'
        self.assertEqual(extract_json_object(text), {"订单编号": "X-1"})

    def test_extract_json_with_trailing_prose_braces(self):
        text = '{"新片投产": "64", "返工投产": ""} （说明：不对，可能 {x} 不是）'
        self.assertEqual(extract_json_object(text), {"新片投产": "64", "返工投产": ""})

    def test_extract_json_missing_raises(self):
        with self.assertRaises(ValueError):
            extract_json_object("没有 JSON")

    def test_clean_vlm_value(self):
        self.assertEqual(vlm_mod.clean_vlm_value("  '空' "), "")
        self.assertEqual(vlm_mod.clean_vlm_value('"PEM"'), "PEM")
        self.assertEqual(vlm_mod.clean_vlm_value(None), "")


class TestCandidateMerge(unittest.TestCase):
    def test_merge_preserves_other_sources_and_replaces_same(self):
        existing = [
            {"value": "70.5", "reason": "rule", "source": "pending_rule"},
            {"value": "old", "reason": "old vlm", "source": "vlm:m"},
        ]
        cand = {"value": "64", "reason": "new", "source": "vlm:m"}
        old_list, new_list = vlm_mod._merge_candidate(json.dumps(existing), "vlm:m", cand)
        self.assertEqual(old_list, existing)
        self.assertEqual(len(new_list), 2)
        self.assertEqual(new_list[0]["source"], "pending_rule")
        self.assertEqual(new_list[1], cand)


class TestRunOpinions(unittest.TestCase):
    def setUp(self):
        base = Path(os.environ.get("FEEDBACK_TMP") or (Path(tempfile.gettempdir()) / "ocr_feedback_tests"))
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = base / f"vlm_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        self.tmp.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = self.tmp / "store"
        self.con = open_db(self.store)
        self.addCleanup(self.con.close)
        initialize(self.con)

        ev = json.loads(FIXTURE.read_text(encoding="utf-8"))
        ev = copy.deepcopy(ev)
        target = None
        for r in ev["records"]:
            # 生产路径要求提取期真实 bbox；测试夹具补齐以反映唯一权威坐标约束
            r["bbox"] = [100, 200, 300, 280]
            if r["field_name"] == "新片投产" and r["grid_row"] == 6:
                r["business_rule_flags"] = [{"code": "OCR_LOW_CONFIDENCE", "message": "low", "detail": {}}]
                r["suggested_candidates"] = [
                    {"value": "999", "reason": "existing rule", "source": "pending_rule"}
                ]
                target = r
            else:
                r["business_rule_flags"] = []
        self.assertIsNotNone(target)
        res = ingest_evidence(self.con, PROJECT_ROOT, ev, source_label="test")
        self.batch_id = res["batch_id"]
        self.flagged = [
            r for r in self.con.execute(
                "SELECT * FROM review_records WHERE batch_id=? AND business_rule_flags <> '[]'",
                (self.batch_id,),
            ).fetchall()
        ]
        self.assertEqual(len(self.flagged), 1)
        self.row = self.flagged[0]

    def _run(self, chat_impl, **kwargs):
        with mock.patch.object(vlm_mod, "get_api_key", return_value="k"), \
                mock.patch.object(vlm_mod, "_GridCache", _FakeGrids), \
                mock.patch.object(vlm_mod, "chat", side_effect=chat_impl):
            return vlm_mod.run_opinions(self.con, PROJECT_ROOT, self.batch_id, sleep_seconds=0, **kwargs)

    def test_dry_run_lists_targets_without_calls(self):
        with mock.patch.object(vlm_mod, "get_api_key", side_effect=AssertionError("no key needed")):
            data = vlm_mod.run_opinions(self.con, PROJECT_ROOT, self.batch_id, dry_run=True)
        self.assertEqual(data["selected"], 1)
        self.assertEqual(data["candidates_written"], 0)
        self.assertEqual(data["records"][0]["status"], "planned")

    def test_candidate_written_final_value_untouched(self):
        data = self._run(lambda *a, **k: {"content": '{"新片投产": "487"}', "elapsed_seconds": 0.1, "usage": {}})
        self.assertEqual(data["candidates_written"], 1)
        row = self.con.execute(
            "SELECT final_value, review_status, suggested_candidates FROM review_records WHERE record_id=?",
            (self.row["record_id"],),
        ).fetchone()
        self.assertEqual(row["final_value"], self.row["final_value"])
        self.assertEqual(row["review_status"], "pending")
        cands = json.loads(row["suggested_candidates"])
        self.assertEqual([c["source"] for c in cands], ["pending_rule", "vlm:glm-4.1v-thinking-flash"])
        self.assertEqual(cands[1]["value"], "487")

    def test_rerun_is_idempotent(self):
        impl = lambda *a, **k: {"content": '{"新片投产": "487"}', "elapsed_seconds": 0.1, "usage": {}}
        first = self._run(impl)
        second = self._run(impl)
        self.assertEqual(first["candidates_written"], 1)
        self.assertEqual(second["candidates_written"], 0)
        self.assertEqual(second["unchanged"], 1)

    def test_vlm_failure_becomes_no_opinion(self):
        def boom(*a, **k):
            raise vlm_mod.VlmCallError("HTTP 429 rate limited", {"status": 429})

        data = self._run(boom)
        self.assertEqual(data["candidates_written"], 0)
        self.assertEqual(data["no_opinion"], 1)
        self.assertEqual(data["records"][0]["status"], "no_opinion")
        row = self.con.execute(
            "SELECT final_value, suggested_candidates FROM review_records WHERE record_id=?",
            (self.row["record_id"],),
        ).fetchone()
        self.assertEqual(row["final_value"], self.row["final_value"])
        self.assertEqual(json.loads(row["suggested_candidates"])[0]["source"], "pending_rule")

    def test_non_numeric_answer_for_number_field_is_no_opinion(self):
        data = self._run(lambda *a, **k: {"content": '{"新片投产": "PES"}', "elapsed_seconds": 0.1, "usage": {}})
        self.assertEqual(data["candidates_written"], 0)
        self.assertEqual(data["no_opinion"], 1)
        self.assertEqual(data["records"][0]["reason"], "VLM_NON_NUMERIC")
        row = self.con.execute(
            "SELECT final_value, suggested_candidates FROM review_records WHERE record_id=?",
            (self.row["record_id"],),
        ).fetchone()
        self.assertEqual(row["final_value"], self.row["final_value"])
        self.assertEqual([c["source"] for c in json.loads(row["suggested_candidates"])], ["pending_rule"])

    def test_manual_confirm_adopts_candidate(self):
        self._run(lambda *a, **k: {"content": '{"新片投产": "486"}', "elapsed_seconds": 0.1, "usage": {}})
        source = vlm_mod.candidate_source("glm-4.1v-thinking-flash")
        res = decide(
            self.con,
            PROJECT_ROOT,
            self.row["record_id"],
            "submit",
            value="486",
            source="candidate",
            candidate_ref=source,
            reviewer="tester",
        )
        self.assertEqual(res["final_value"], "486")
        self.assertEqual(res["review_status"], "corrected")
        self.assertEqual(res["correction_type"], "adopt_candidate")
        correction = self.con.execute(
            "SELECT candidate_source FROM correction_records WHERE record_id=?",
            (self.row["record_id"],),
        ).fetchone()
        self.assertEqual(correction["candidate_source"], source)

    def test_unknown_batch_raises(self):
        with self.assertRaises(FeedbackError) as ctx:
            vlm_mod.run_opinions(self.con, PROJECT_ROOT, "b_doesnotexist", dry_run=True)
        self.assertEqual(ctx.exception.code, "BATCH_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
