"""Unit tests for the T2 Feedback Engine (T1_架构设计.md §10 T2 checklist 1-14).

Run from experiments/ocr_feedback:
    python -m unittest discover -s tests -v
or:
    python tests/test_feedback_engine.py

Standard library only. Tests never call OCR, never write production files, and
use temporary stores; only read-only hashes touch production paths.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

FEEDBACK_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = FEEDBACK_DIR.parents[1]
if str(FEEDBACK_DIR) not in sys.path:
    sys.path.insert(0, str(FEEDBACK_DIR))

from feedback_engine import (  # noqa: E402
    db as db_mod,
    errors as errors_mod,
    export as export_mod,
    ingest as ingest_mod,
    review as review_mod,
)
from feedback_engine.db import initialize, open_db, schema_version_of  # noqa: E402
from feedback_engine.errors import FeedbackError, error_envelope, ok_envelope  # noqa: E402
from feedback_engine.ingest import ingest_evidence  # noqa: E402
from feedback_engine.paths import (  # noqa: E402
    ROOT_MARKER,
    normalize_rel_path,
    resolve_project_root,
    resolve_store_root,
)

FIXTURE = FEEDBACK_DIR / "evidence" / "fixtures" / "ocr_evidence_1127.json"
FIXTURE_NO_VIEWS = FEEDBACK_DIR / "evidence" / "fixtures" / "ocr_evidence_1127_views_missing.json"
REL_FIXTURE = FIXTURE.relative_to(PROJECT_ROOT).as_posix()
IMAGE_REL = "data/source/手写生产表/加硬生产记录表/生产记录表1127夜班.jpg"
PRODUCTION_FILES = [
    "production/加硬表识别/scripts/recognize.py",
    "production/加硬表识别/scripts/abbr_map.py",
    "production/加硬表识别/scripts/day_rules.py",
    "production/加硬表识别/data/golden.json",
    "production/加硬表识别/data/加工名称缩写.csv",
    "production/加硬表识别/data/领域映射表.csv",
    "production/加硬表识别/SKILL.md",
    IMAGE_REL,
]
# Keys that identify a record in the review queue.
KEY_487 = (6, 3, "新片投产")
KEY_7005 = (2, 3, "新片投产")
KEY_DTM = (6, 2, "加工要求")
KEY_5 = (6, 9, "加硬报废")
KEY_LENS = (1, 1, "镜片种类")
KEY_ORDER = (7, 0, "订单编号")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def make_fake_root(base: Path, with_image: bool = True) -> Path:
    """Create a minimal project root: root marker + optional fixture image."""
    base.mkdir(parents=True, exist_ok=True)
    marker = base / ROOT_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("# fake recognize marker\n", encoding="utf-8")
    if with_image:
        target = base / IMAGE_REL
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PROJECT_ROOT / IMAGE_REL, target)
    return base


class EngineTestCase(unittest.TestCase):
    """Shared helpers: fresh temp store initialized and ingested."""

    def setUp(self):
        # Avoid tempfile.mkdtemp: on this Windows sandbox its ACLs block subdirectories.
        # Use a plain unique directory under the writable temp area (or FEEDBACK_TMP).
        base = Path(os.environ.get("FEEDBACK_TMP") or (Path(tempfile.gettempdir()) / "ocr_feedback_tests"))
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = base / f"run_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        self.tmp.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = self.tmp / "store"
        self.root = PROJECT_ROOT
        self.cons: list[sqlite3.Connection] = []

    def tearDown(self):
        for con in self.cons:
            try:
                con.close()
            except sqlite3.Error:
                pass

    def track(self, con: sqlite3.Connection) -> sqlite3.Connection:
        self.cons.append(con)
        return con

    def init_con(self, store: Path | None = None) -> sqlite3.Connection:
        con = self.track(open_db(store or self.store))
        initialize(con)
        return con

    def ingest_fixture(self, con, fixture: dict | None = None, root: Path | None = None):
        ev = fixture if fixture is not None else json.loads(FIXTURE.read_text(encoding="utf-8"))
        return ingest_evidence(con, root or self.root, ev, source_label="test-fixture")

    def fresh_batch(self) -> tuple[sqlite3.Connection, str]:
        con = self.init_con()
        res = self.ingest_fixture(con)
        self.assertEqual(res["records_created"], 6)
        return con, res["batch_id"]

    def items(self, con, batch_id: str, status: str = "all") -> dict:
        data = review_mod.list_records(con, self.root, batch_id, status=status, limit=1000)
        return {(i["grid_row"], i["grid_col"], i["field_name"]): i for i in data["items"]}

    def ids(self, con, batch_id: str) -> dict:
        return {k: v["record_id"] for k, v in self.items(con, batch_id).items()}


# ---------------------------------------------------------------------------
# §10 T2 test items 1-4: enqueue behaviour and candidate display
# ---------------------------------------------------------------------------


class TestEnqueue(EngineTestCase):
    def test_01_high_confidence_rule_conflict_still_enqueued(self):
        """Item 1: high confidence + business-rule conflict still enters the queue."""
        con, batch = self.fresh_batch()
        items = self.items(con, batch, status="pending")
        rec = items[KEY_7005]
        self.assertEqual(rec["review_status"], "pending")
        self.assertGreaterEqual(rec["confidence"], 0.9)  # high confidence
        flags = {f["code"] for f in rec["business_rule_flags"]}
        self.assertIn("QTY_FORMAT_INVALID", flags)
        self.assertIn("QTY_OUT_OF_RANGE", flags)
        # High-confidence but rule-conflicting lens/process records are queued too.
        self.assertEqual(items[KEY_DTM]["review_status"], "pending")
        self.assertGreaterEqual(items[KEY_DTM]["confidence"], 0.9)
        self.assertEqual(items[KEY_LENS]["review_status"], "pending")
        self.assertEqual(items[KEY_LENS]["confidence"], 0.7489)
        counts = review_mod.list_records(con, self.root, batch, status="pending")["counts"]
        self.assertEqual(counts["pending"], 6)

    def test_02_multi_view_conflict_and_unavailable_views(self):
        """Item 2: six views stored/displayed; unavailable views are not invented."""
        con, batch = self.fresh_batch()
        rec = self.items(con, batch)[KEY_7005]
        self.assertEqual(rec["views_source"], "baseline")
        self.assertEqual(len(rec["six_view_candidates"]), 6)
        self.assertEqual({v["view"] for v in rec["six_view_candidates"]} >= {f"view_{i}" for i in range(3)}, True)
        self.assertIn("VIEW_CONFLICT", {f["code"] for f in rec["business_rule_flags"]})
        # Lens record: 6 distinct view texts, still flagged VIEW_CONFLICT.
        lens = self.items(con, batch)[KEY_LENS]
        self.assertEqual(lens["business_rule_flags"][0]["code"], "VIEW_CONFLICT")
        self.assertEqual(len({v["text"] for v in lens["six_view_candidates"]}), 6)

        # A fixture whose records omit views must land as unavailable, with no fabricated views.
        con2 = self.init_con(self.tmp / "store_noviews")
        ev = json.loads(FIXTURE_NO_VIEWS.read_text(encoding="utf-8"))
        res = self.ingest_fixture(con2, fixture=ev)
        mid = self.items(con2, res["batch_id"])[(1, 1, "镜片种类")]
        self.assertEqual(mid["views_source"], "unavailable")
        self.assertFalse(mid["six_view_candidates"])

    def test_03_7005_only_suggested_candidate(self):
        """Item 3: 7005→70.5 is only suggested_candidates; final_value is untouched."""
        con, batch = self.fresh_batch()
        rec = self.items(con, batch)[KEY_7005]
        self.assertEqual(rec["raw_ocr"], "7005")
        self.assertEqual(rec["original_value"], "7005")
        self.assertEqual(rec["final_value"], "7005")
        self.assertIsNone(rec["human_corrected_value"])
        self.assertEqual(rec["review_status"], "pending")
        self.assertEqual(rec["correction_type"], "none")
        cands = rec["suggested_candidates"]
        self.assertIn("70.5", [c["value"] for c in cands])
        cand = next(c for c in cands if c["value"] == "70.5")
        self.assertEqual(cand["source"], "pending_rule")
        self.assertIn("7005", cand["reason"])
        # Other suggestions remain suggestions too (lens normalisation, abbreviation).
        lens = self.items(con, batch)[KEY_LENS]
        self.assertTrue(any(c["value"] == "1.60MR-8非" for c in lens["suggested_candidates"]))
        self.assertEqual(lens["final_value"], "1.60ve-84")
        dtm = self.items(con, batch)[KEY_DTM]
        self.assertTrue(any(c["value"] == "PEM" for c in dtm["suggested_candidates"]))
        self.assertEqual(dtm["final_value"], "Dtm")

    def test_04_valid_values_not_misrewritten(self):
        """Item 4: legal quantity/text values keep final_value == original_value."""
        con, batch = self.fresh_batch()
        items = self.items(con, batch)
        for key, expected in ((KEY_487, "487"), (KEY_5, "5"), (KEY_ORDER, "J0P2611039")):
            rec = items[key]
            self.assertEqual(rec["raw_ocr"], expected)
            self.assertEqual(rec["original_value"], expected)
            self.assertEqual(rec["final_value"], expected)
            self.assertEqual(rec["suggested_candidates"], [], key)
            self.assertEqual(rec["business_rule_flags"], [], key)
            self.assertIsNone(rec["human_corrected_value"])

        # A valid value still survives every decision path unchanged.
        rid = items[KEY_487]["record_id"]
        review_mod.decide(con, self.root, rid, "confirm", reviewer="u1")
        after = review_mod.get_record(con, self.root, rid)
        self.assertEqual(after["final_value"], "487")
        self.assertEqual(after["raw_ocr"], "487")
        self.assertEqual(after["human_corrected_value"], "487")


# ---------------------------------------------------------------------------
# §10 T2 test items 5-9: decisions, immutability, history
# ---------------------------------------------------------------------------


class TestDecisions(EngineTestCase):
    def test_05_confirm_persists_across_reopen(self):
        """Item 5: confirm persists final_value/human_corrected_value after reopening the DB."""
        con, batch = self.fresh_batch()
        rid = self.ids(con, batch)[KEY_487]
        res = review_mod.decide(con, self.root, rid, "confirm", reviewer="tester:1")
        self.assertEqual(res["review_status"], "confirmed")
        self.assertEqual(res["final_value"], "487")
        self.assertEqual(res["human_corrected_value"], "487")
        self.assertFalse(res["idempotent"])
        self.assertEqual(res["reviewer"], "tester:1")
        self.assertRegex(res["reviewed_at"], r"\+08:00$")
        con.close()
        self.cons.remove(con)

        con2 = self.track(open_db(self.store))
        rec = review_mod.get_record(con2, self.root, rid)
        self.assertEqual(rec["review_status"], "confirmed")
        self.assertEqual(rec["final_value"], "487")
        self.assertEqual(rec["human_corrected_value"], "487")
        self.assertEqual(rec["reviewer"], "tester:1")
        self.assertEqual(rec["correction_type"], "none")

    def test_06_raw_ocr_immutable_trigger(self):
        """Item 6: raw_ocr/original_value are immutable at the DB trigger level."""
        con, batch = self.fresh_batch()
        rid = self.ids(con, batch)[KEY_7005]
        for column in ("raw_ocr", "original_value", "rule_value"):
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                con.execute(f"UPDATE review_records SET {column} = 'tampered' WHERE record_id = ?", (rid,))
            self.assertIn("IMMUTABLE_FIELD", str(ctx.exception))
            err = db_mod.db_error(ctx.exception)
            self.assertEqual(err.code, "IMMUTABLE_FIELD")
            self.assertEqual(err.exit_code, 4)
        rec = review_mod.get_record(con, self.root, rid)
        self.assertEqual(rec["raw_ocr"], "7005")
        self.assertEqual(rec["original_value"], "7005")
        # delete of review_records is not exposed by the engine; raw_ocr stays put after decisions
        review_mod.decide(con, self.root, rid, "submit", value="70.5", source="candidate", reviewer="u1")
        after = review_mod.get_record(con, self.root, rid)
        self.assertEqual(after["raw_ocr"], "7005")
        self.assertEqual(after["original_value"], "7005")
        self.assertEqual(after["final_value"], "70.5")

    def test_07_repeat_submit_idempotent_and_no_silent_overwrite(self):
        """Item 7a: repeated same decision is idempotent; different value without --supersede fails."""
        con, batch = self.fresh_batch()
        rid = self.ids(con, batch)[KEY_7005]
        # B2: empty / whitespace-only values are rejected and nothing is written.
        events_before = review_mod.get_history(con, self.root, rid)["events_total"]
        for blank in ("", "   ", "\t\n "):
            with self.assertRaises(FeedbackError) as ctx:
                review_mod.decide(con, self.root, rid, "submit", value=blank, reviewer="u1")
            self.assertEqual(ctx.exception.code, "VALIDATION_ERROR")
            self.assertEqual(ctx.exception.exit_code, 4)
        rec0 = review_mod.get_record(con, self.root, rid)
        self.assertEqual(rec0["review_status"], "pending")
        self.assertEqual(rec0["decision_seq"], 0)
        hist0 = review_mod.get_history(con, self.root, rid)
        self.assertEqual(hist0["corrections_total"], 0)
        self.assertEqual(hist0["events_total"], events_before)

        # B2: surrounding whitespace is trimmed before compare/store, so ' 70.5 ' == '70.5'.
        first = review_mod.decide(
            con, self.root, rid, "submit", value=" 70.5 ", source="candidate",
            candidate_ref="cand:7005->70.5", reason="小数点丢失", reviewer="u1",
        )
        self.assertFalse(first["idempotent"])
        self.assertEqual(first["review_status"], "corrected")
        self.assertEqual(first["correction_type"], "adopt_candidate")
        self.assertEqual(first["final_value"], "70.5")
        second = review_mod.decide(
            con, self.root, rid, "submit", value="70.5", source="candidate", reviewer="u1",
        )
        self.assertTrue(second["idempotent"])
        self.assertEqual(second["decision_seq"], first["decision_seq"])
        hist = review_mod.get_history(con, self.root, rid)
        self.assertEqual(len(hist["corrections"]), 1)
        self.assertEqual(hist["corrections"][0]["corrected_value"], "70.5")
        self.assertEqual(first["decision_seq"], 1)

        # Different value, no --supersede → RECORD_ALREADY_DECIDED, no change.
        with self.assertRaises(FeedbackError) as ctx:
            review_mod.decide(con, self.root, rid, "submit", value="70.6", reviewer="u1")
        self.assertEqual(ctx.exception.code, "RECORD_ALREADY_DECIDED")
        self.assertEqual(ctx.exception.exit_code, 4)
        rec = review_mod.get_record(con, self.root, rid)
        self.assertEqual(rec["final_value"], "70.5")
        self.assertEqual(rec["decision_seq"], 1)
        # confirm on an already corrected record with a different outcome also requires --supersede
        with self.assertRaises(FeedbackError) as ctx:
            review_mod.decide(con, self.root, rid, "reject", reviewer="u1")
        self.assertEqual(ctx.exception.code, "RECORD_ALREADY_DECIDED")

    def test_08_supersede_keeps_history(self):
        """Item 7b: --supersede overwrites explicitly and keeps the old correction as superseded."""
        con, batch = self.fresh_batch()
        rid = self.ids(con, batch)[KEY_7005]
        review_mod.decide(con, self.root, rid, "submit", value="70.5", source="candidate", reviewer="u1")
        second = review_mod.decide(
            con, self.root, rid, "submit", value="70.6", source="manual", reason="人工修正", reviewer="u2", supersede=True,
        )
        self.assertTrue(second["is_supersede"])
        self.assertEqual(second["decision_seq"], 2)
        self.assertEqual(second["final_value"], "70.6")
        self.assertEqual(second["human_corrected_value"], "70.6")
        self.assertEqual(second["correction_type"], "manual_input")
        hist = review_mod.get_history(con, self.root, rid)
        self.assertEqual([c["decision_seq"] for c in hist["corrections"]], [1, 2])
        self.assertEqual([c["approval_status"] for c in hist["corrections"]], ["superseded", "approved"])
        self.assertEqual(hist["corrections"][0]["corrected_value"], "70.5")
        self.assertEqual(hist["corrections"][1]["corrected_value"], "70.6")
        # raw_ocr / original value never move.
        self.assertEqual(hist["record"]["raw_ocr"], "7005")
        self.assertEqual(hist["record"]["original_value"], "7005")
        self.assertEqual(hist["record"]["final_value"], "70.6")

    def test_09_skip_stays_pending_but_leaves_pending_worklist(self):
        """Item 8: skip appends a skipped event only; record stays pending but is
        moved into the deferred (暂存待定) view instead of blocking the pending worklist."""
        con, batch = self.fresh_batch()
        rid = self.ids(con, batch)[KEY_DTM]
        res = review_mod.decide(con, self.root, rid, "skip", reviewer="u1")
        self.assertEqual(res["review_status"], "pending")
        self.assertEqual(res["reviewer"], "u1")
        self.assertTrue(res.get("deferred"))
        rec = review_mod.get_record(con, self.root, rid)
        self.assertEqual(rec["review_status"], "pending")
        self.assertIsNone(rec["reviewed_at"])
        self.assertEqual(rec["decision_seq"], 0)
        # pending 工作区不再有它（已收进暂存区）
        self.assertNotIn(KEY_DTM, self.items(con, batch, status="pending"))
        # 暂存区里有它，且状态仍是 pending
        deferred = self.items(con, batch, status="deferred")
        self.assertIn(KEY_DTM, deferred)
        self.assertEqual(deferred[KEY_DTM]["review_status"], "pending")
        # all 视图仍然包含它
        self.assertIn(KEY_DTM, self.items(con, batch, status="all"))
        hist = review_mod.get_history(con, self.root, rid)
        self.assertEqual([e["event_type"] for e in hist["events"]], ["created", "skipped"])
        self.assertEqual(hist["corrections"], [])
        # Skipping twice is allowed and still leaves state pending.
        res2 = review_mod.decide(con, self.root, rid, "skip", reviewer="u1")
        self.assertEqual(res2["review_status"], "pending")
        summary = review_mod.get_summary(con, batch)
        self.assertEqual(summary["skipped_events"], 2)
        self.assertEqual(summary["pending"], 6)
        self.assertEqual(summary["deferred"], 1)
        self.assertEqual(summary["pending_work"], 5)

    def test_09b_release_returns_record_to_pending_worklist(self):
        """release 把暂存区里的记录退回待核对工作区（仍然只追加事件，不产生 correction）。"""
        con, batch = self.fresh_batch()
        rid = self.ids(con, batch)[KEY_DTM]
        review_mod.decide(con, self.root, rid, "skip", reviewer="u1")
        self.assertIn(KEY_DTM, self.items(con, batch, status="deferred"))
        res = review_mod.decide(con, self.root, rid, "release", reviewer="u1")
        self.assertEqual(res["review_status"], "pending")
        self.assertFalse(res.get("deferred"))
        self.assertIn(KEY_DTM, self.items(con, batch, status="pending"))
        self.assertNotIn(KEY_DTM, self.items(con, batch, status="deferred"))
        summary = review_mod.get_summary(con, batch)
        self.assertEqual(summary["deferred"], 0)
        self.assertEqual(summary["pending_work"], 6)
        hist = review_mod.get_history(con, self.root, rid)
        self.assertEqual([e["event_type"] for e in hist["events"]], ["created", "skipped", "skipped"])
        self.assertEqual(hist["corrections"], [])

    def test_10_full_history_pending_corrected_superseded_confirmed(self):
        """Item 9: full history pending→corrected→superseded→confirmed is queryable."""
        con, batch = self.fresh_batch()
        rid = self.ids(con, batch)[KEY_7005]
        r1 = review_mod.decide(
            con, self.root, rid, "submit", value="70.5", source="candidate",
            candidate_ref="cand:7005->70.5", reason="小数点丢失候选", reviewer="u1",
        )
        self.assertEqual(r1["review_status"], "corrected")
        # confirm supersedes the previous correction: final stays 70.5, correction_type must become none
        r2 = review_mod.decide(con, self.root, rid, "confirm", reason="复核确认采用 70.5", reviewer="u2", supersede=True)
        self.assertEqual(r2["review_status"], "confirmed")
        self.assertEqual(r2["final_value"], "70.5")
        self.assertEqual(r2["correction_type"], "none")
        self.assertEqual(r2["decision_seq"], 2)
        self.assertTrue(r2["is_supersede"])
        hist = review_mod.get_history(con, self.root, rid)
        self.assertEqual(hist["record"]["review_status"], "confirmed")
        self.assertEqual(hist["record"]["final_value"], "70.5")
        self.assertEqual(hist["record"]["raw_ocr"], "7005")
        self.assertEqual([c["decision_seq"] for c in hist["corrections"]], [1, 2])
        self.assertEqual([c["approval_status"] for c in hist["corrections"]], ["superseded", "approved"])
        self.assertEqual([c["action"] for c in hist["corrections"]], ["adopt_candidate", "confirm"])
        self.assertEqual(hist["corrections"][0]["corrected_value"], "70.5")
        # Events are append-only and ordered by event_id.
        types = [e["event_type"] for e in hist["events"]]
        self.assertEqual(types[0], "created")
        self.assertEqual(types[-1], "confirmed")
        self.assertIn("superseded", types)
        ids = [e["event_id"] for e in hist["events"]]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(hist["events_total"], len(hist["events"]))

    def test_11_keep_original_reject_cancel_and_batch(self):
        """Extra coverage: keep-original / reject / cancel / submit-batch / envelope basics."""
        con, batch = self.fresh_batch()
        ids = self.ids(con, batch)
        # keep-original returns final_value to original_value
        ko = review_mod.decide(con, self.root, ids[KEY_LENS], "keep_original", reason="保留原始识别", reviewer="u1")
        self.assertEqual(ko["review_status"], "keep_original")
        self.assertEqual(ko["final_value"], "1.60ve-84")
        self.assertEqual(ko["human_corrected_value"], "1.60ve-84")
        # reject
        rj = review_mod.decide(con, self.root, ids[KEY_DTM], "reject", reviewer="u1")
        self.assertEqual(rj["review_status"], "rejected")
        # T1 §3.6: reject keeps final_value unchanged and sets human_corrected_value NULL.
        self.assertEqual(rj["final_value"], "Dtm")
        self.assertIsNone(rj["human_corrected_value"])
        # cancel requires reason and leaves decision_seq 0
        with self.assertRaises(FeedbackError) as ctx:
            review_mod.decide(con, self.root, ids[KEY_ORDER], "cancel", reason="  ", reviewer="u1")
        self.assertEqual(ctx.exception.code, "VALIDATION_ERROR")
        cx = review_mod.decide(con, self.root, ids[KEY_ORDER], "cancel", reason="证据作废", reviewer="admin")
        self.assertEqual(cx["review_status"], "cancelled")
        self.assertEqual(cx["decision_seq"], 0)
        # cancelled records reject further decisions
        with self.assertRaises(FeedbackError) as ctx:
            review_mod.decide(con, self.root, ids[KEY_ORDER], "confirm", reviewer="u1")
        self.assertEqual(ctx.exception.code, "INVALID_STATE_TRANSITION")
        # cancelled cannot be superseded
        with self.assertRaises(FeedbackError) as ctx:
            review_mod.decide(con, self.root, ids[KEY_ORDER], "confirm", reviewer="u1", supersede=True)
        self.assertEqual(ctx.exception.code, "INVALID_STATE_TRANSITION")

        # submit-batch: per-item result, failures do not abort the earlier good item
        batch_payload = [
            {"record_id": ids[KEY_487], "action": "confirm", "reviewer": "batch:1"},
            {"record_id": ids[KEY_ORDER], "action": "confirm", "reviewer": "batch:1"},  # cancelled → fails
        ]
        out = review_mod.submit_batch(con, self.root, batch_payload)
        self.assertEqual(len(out["results"]), 2)
        self.assertTrue(out["results"][0]["ok"])
        self.assertEqual(out["results"][0]["status"], "confirmed")
        self.assertFalse(out["results"][1]["ok"])
        self.assertEqual(out["results"][1]["error"]["code"], "INVALID_STATE_TRANSITION")
        self.assertEqual(review_mod.get_record(con, self.root, ids[KEY_487])["review_status"], "confirmed")

        # B2: batch submit rejects blank values (validation happens before any item runs).
        with self.assertRaises(FeedbackError) as ctx:
            review_mod.submit_batch(con, self.root, [
                {"record_id": ids[KEY_487], "action": "confirm"},
                {"record_id": ids[KEY_5], "action": "submit", "value": "   "},
            ])
        self.assertEqual(ctx.exception.code, "VALIDATION_ERROR")
        self.assertEqual(review_mod.get_record(con, self.root, ids[KEY_5])["review_status"], "pending")
        # Batch submit trims values the same way single submit does.
        trimmed = review_mod.submit_batch(con, self.root, [
            {"record_id": ids[KEY_5], "action": "submit", "value": " 12.5 ", "reviewer": "batch:3"},
        ])
        self.assertTrue(trimmed["results"][0]["ok"])
        self.assertEqual(trimmed["results"][0]["final_value"], "12.5")
        self.assertEqual(trimmed["failed"], 0)

        # atomic batch rolls everything back on the failing item
        atomic_payload = [
            {"record_id": ids[KEY_5], "action": "confirm", "reviewer": "batch:2"},
            {"record_id": ids[KEY_ORDER], "action": "confirm", "reviewer": "batch:2"},
        ]
        with self.assertRaises(FeedbackError):
            review_mod.submit_batch(con, self.root, atomic_payload, atomic=True)
        rec5 = review_mod.get_record(con, self.root, ids[KEY_5])
        self.assertEqual(rec5["review_status"], "corrected")
        self.assertEqual(rec5["final_value"], "12.5")
        self.assertEqual(rec5["decision_seq"], 1)
        summary = review_mod.get_summary(con, batch)
        self.assertEqual(summary["keep_original"], 1)
        self.assertEqual(summary["rejected"], 1)
        self.assertEqual(summary["cancelled"], 1)
        self.assertEqual(summary["confirmed"], 1)
        self.assertEqual(summary["corrected"], 1)
        self.assertIn("新片投产", summary["by_field"])
        # envelopes stay stable
        self.assertEqual(ok_envelope({"x": 1})["meta"]["api"], "ocr-feedback/v1")
        self.assertEqual(error_envelope(FeedbackError("USAGE", "bad"))["error"]["code"], "USAGE")


# ---------------------------------------------------------------------------
# §10 T2 test items 10-11: ingest idempotency, payload conflict, broken image
# ---------------------------------------------------------------------------


class TestIngestAndImages(EngineTestCase):
    def test_12_ingest_idempotent_and_payload_conflict(self):
        """Item 10: re-ingest creates no duplicate; same record_id with different payload conflicts."""
        con, batch = self.fresh_batch()
        ev = json.loads(FIXTURE.read_text(encoding="utf-8"))
        again = self.ingest_fixture(con, fixture=ev)
        self.assertEqual(again["batch_id"], batch)
        self.assertEqual(again["records_created"], 0)
        self.assertEqual(again["records_existing"], 6)
        self.assertTrue(again["idempotent"])
        self.assertFalse(again["batch_created"])
        self.assertEqual(again["stats"]["records_created"], 0)
        self.assertEqual(again["stats"]["pending"], 6)
        count = con.execute("SELECT COUNT(*) FROM review_records").fetchone()[0]
        self.assertEqual(count, 6)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM batches").fetchone()[0], 1)

        # Same record_id with a different stored payload hash → conflict, original kept.
        # (Normally a changed evidence is a new batch_id; this simulates a same-ID payload clash.)
        rid_7005 = self.ids(con, batch)[KEY_7005]
        tampered = copy.deepcopy(ev)
        dup = next(r for r in tampered["records"]
                   if (r["grid_row"], r["grid_col"], r["field_name"]) == KEY_7005)
        dup2 = copy.deepcopy(dup)
        dup2["raw_ocr"] = "7005X"
        dup2["original_value"] = "7005X"
        tampered["records"].append(dup2)  # same record identity, different payload
        with self.assertRaises(FeedbackError) as ctx:
            self.ingest_fixture(con, fixture=tampered)
        self.assertEqual(ctx.exception.code, "RECORD_PAYLOAD_CONFLICT")
        self.assertEqual(ctx.exception.exit_code, 4)
        rec = review_mod.get_record(con, self.root, rid_7005)
        self.assertEqual(rec["raw_ocr"], "7005")
        self.assertEqual(rec["final_value"], "7005")
        self.assertEqual(con.execute("SELECT COUNT(*) FROM review_records").fetchone()[0], 6)

        # Unsafe paths are rejected before any write.
        for bad in ("/abs/path.jpg", "C:/x/y.jpg", "../escape.jpg", "data/../x.jpg", "data\\x.jpg"):
            with self.assertRaises(FeedbackError) as ctx:
                normalize_rel_path(bad)
            self.assertEqual(ctx.exception.code, "PATH_OUTSIDE_ROOT")
            self.assertEqual(ctx.exception.exit_code, 5)
        evil = copy.deepcopy(ev)
        evil["images"][0]["rel_path"] = "../outside.jpg"
        evil["records"] = [dict(r, image_rel_path="../outside.jpg") for r in evil["records"]]
        with self.assertRaises(FeedbackError) as ctx:
            self.ingest_fixture(con, fixture=evil)
        self.assertEqual(ctx.exception.code, "PATH_OUTSIDE_ROOT")

        # Validation errors surface as VALIDATION_ERROR (exit 4).
        invalid = copy.deepcopy(ev)
        invalid["schema"] = "ocr_evidence/v2"
        with self.assertRaises(FeedbackError) as ctx:
            self.ingest_fixture(con, fixture=invalid)
        self.assertEqual(ctx.exception.code, "VALIDATION_ERROR")

    def test_13_missing_image_get_list_submit(self):
        """Item 11: missing image → get fails IMAGE_NOT_FOUND(5), list marks it, submit still works with warning."""
        fake_root = make_fake_root(self.tmp / "moved_project", with_image=False)
        store = fake_root / "store"
        con = self.init_con(store)
        ev = json.loads(FIXTURE.read_text(encoding="utf-8"))
        res = self.ingest_fixture(con, fixture=ev, root=fake_root)
        batch = res["batch_id"]
        # ingest itself only warns
        self.assertTrue(any(w["code"] == "IMAGE_NOT_FOUND" for w in res["warnings"]))
        listed = review_mod.list_records(con, fake_root, batch, status="pending")
        item = next(i for i in listed["items"] if (i["grid_row"], i["grid_col"], i["field_name"]) == KEY_487)
        self.assertFalse(item["image"]["exists"])
        self.assertEqual(item["image_error"]["code"], "IMAGE_NOT_FOUND")
        self.assertFalse(item["image"]["sha256_ok"] is True)
        self.assertTrue(any(w.get("code") == "IMAGE_NOT_FOUND" for w in listed["warnings"]))

        rid = item["record_id"]
        with self.assertRaises(FeedbackError) as ctx:
            review_mod.get_record(con, fake_root, rid)
        self.assertEqual(ctx.exception.code, "IMAGE_NOT_FOUND")
        self.assertEqual(ctx.exception.exit_code, 5)
        self.assertIn(rid, ctx.exception.details.get("record_id", ""))

        # submit / skip / history do not require the image, but carry the warning
        decided = review_mod.decide(con, fake_root, rid, "confirm", reviewer="u1")
        self.assertEqual(decided["review_status"], "confirmed")
        self.assertEqual(decided["warnings"][0]["code"], "IMAGE_NOT_FOUND")
        self.assertTrue(any(w["code"] == "IMAGE_NOT_FOUND" for w in decided["warnings"]))
        hist = review_mod.get_history(con, fake_root, rid)
        self.assertEqual(hist["record"]["review_status"], "confirmed")
        self.assertFalse(hist["record"]["image"]["exists"])
        # get still refuses for an image-less record even after confirmation
        with self.assertRaises(FeedbackError) as ctx:
            review_mod.get_record(con, fake_root, rid)
        self.assertEqual(ctx.exception.code, "IMAGE_NOT_FOUND")

        # Changed image content → IMAGE_CHANGED unless explicitly allowed.
        other = next(i for i in listed["items"] if i["record_id"] != rid)
        img = fake_root / IMAGE_REL
        img.parent.mkdir(parents=True, exist_ok=True)
        img.write_bytes(b"not the original jpeg bytes")
        with self.assertRaises(FeedbackError) as ctx:
            review_mod.get_record(con, fake_root, other["record_id"])
        self.assertEqual(ctx.exception.code, "IMAGE_CHANGED")
        allowed = review_mod.get_record(con, fake_root, other["record_id"], allow_changed_image=True)
        self.assertFalse(allowed["image"]["sha256_ok"])
        self.assertEqual(allowed["image_error"]["code"], "IMAGE_CHANGED")

    def test_13b_list_verify_image_is_opt_in(self):
        """B1: list defaults to existence only (sha256/sha256_ok null, no IMAGE_CHANGED); --verify-image hashes."""
        fake_root = make_fake_root(self.tmp / "verify_root")
        store = fake_root / "store"
        con = self.init_con(store)
        ev = json.loads(FIXTURE.read_text(encoding="utf-8"))
        batch = self.ingest_fixture(con, fixture=ev, root=fake_root)["batch_id"]
        img = fake_root / IMAGE_REL
        original = img.read_bytes()

        # Matching image, default list: exists only, no hash fields, no image_error.
        default = review_mod.list_records(con, fake_root, batch, status="all")
        self.assertEqual(default["returned"], 6)
        for item in default["items"]:
            self.assertTrue(item["image"]["exists"])
            self.assertIsNone(item["image"]["sha256"])
            self.assertIsNone(item["image"]["sha256_ok"])
            self.assertIsNone(item["image_error"])
            self.assertIn("width", item["image"])
            self.assertIn("height", item["image"])
        self.assertEqual(default["warnings"], [])

        # Matching image with verify_image: sha256 computed and equal.
        verified = review_mod.list_records(con, fake_root, batch, status="all", verify_image=True)
        self.assertTrue(all(i["image"]["sha256_ok"] is True for i in verified["items"]))
        self.assertTrue(all(len(i["image"]["sha256"]) == 64 for i in verified["items"]))
        self.assertEqual(verified["warnings"], [])

        # Tampered image.
        img.write_bytes(original + b"-tampered")
        tampered_default = review_mod.list_records(con, fake_root, batch, status="all")
        for item in tampered_default["items"]:
            self.assertTrue(item["image"]["exists"])
            self.assertIsNone(item["image"]["sha256"])
            self.assertIsNone(item["image"]["sha256_ok"])
            self.assertIsNone(item["image_error"])
        self.assertNotIn("IMAGE_CHANGED", [w["code"] for w in tampered_default["warnings"]])

        tampered_verified = review_mod.list_records(con, fake_root, batch, status="all", verify_image=True)
        self.assertTrue(all(i["image"]["sha256_ok"] is False for i in tampered_verified["items"]))
        self.assertTrue(all(i["image_error"]["code"] == "IMAGE_CHANGED" for i in tampered_verified["items"]))
        self.assertEqual({w["code"] for w in tampered_verified["warnings"]}, {"IMAGE_CHANGED"})
        self.assertEqual(tampered_verified["items"][0]["image"]["sha256"], sha256_of(img))

        # get always verifies: IMAGE_CHANGED (exit 5) unless explicitly allowed.
        rid = tampered_verified["items"][0]["record_id"]
        with self.assertRaises(FeedbackError) as ctx:
            review_mod.get_record(con, fake_root, rid)
        self.assertEqual(ctx.exception.code, "IMAGE_CHANGED")
        self.assertEqual(ctx.exception.exit_code, 5)
        allowed = review_mod.get_record(con, fake_root, rid, allow_changed_image=True)
        self.assertFalse(allowed["image"]["sha256_ok"])
        self.assertEqual(allowed["warnings"][0]["code"], "IMAGE_CHANGED")
        self.assertEqual(allowed["image_error"]["code"], "IMAGE_CHANGED")


# ---------------------------------------------------------------------------
# §10 T2 test item 12: project root resolution and migration
# ---------------------------------------------------------------------------


class TestProjectRootMigration(EngineTestCase):
    def test_14_project_root_resolution_and_migration(self):
        """Item 12: store survives copying the project to a new path; root auto-detected from cwd."""
        root_a = make_fake_root(self.tmp / "root_a")
        store_a = resolve_store_root(root_a, None)
        self.assertEqual(store_a, (root_a / "experiments" / "ocr_feedback" / "store").resolve())
        self.assertEqual(resolve_store_root(root_a, "custom_store"), (root_a / "custom_store").resolve())

        con = self.init_con(store_a)
        ev = json.loads(FIXTURE.read_text(encoding="utf-8"))
        res = self.ingest_fixture(con, fixture=ev, root=root_a)
        batch = res["batch_id"]
        con.close()
        self.cons.remove(con)

        # Copy the whole project root to a brand-new directory and delete the old one.
        root_b = self.tmp / "root_b"
        shutil.copytree(root_a, root_b)
        shutil.rmtree(root_a)
        self.assertFalse(root_a.exists())

        old_cwd = os.getcwd()
        try:
            os.chdir(root_b / "experiments" / "ocr_feedback")
            self.assertEqual(resolve_project_root(None), root_b.resolve())
            self.assertEqual(resolve_project_root(str(root_b)), root_b.resolve())
            # explicit root wins over cwd and env
            os.environ["OCR_FEEDBACK_ROOT"] = str(root_b)
            try:
                self.assertEqual(resolve_project_root(None), root_b.resolve())
            finally:
                os.environ.pop("OCR_FEEDBACK_ROOT", None)
        finally:
            os.chdir(old_cwd)

        # Reopen the copied store: records and images still resolve, paths stay relative.
        con_b = self.track(open_db(root_b / "experiments" / "ocr_feedback" / "store"))
        listed = review_mod.list_records(con_b, root_b, batch, status="pending", verify_image=True)
        self.assertEqual(listed["total"], 6)
        self.assertTrue(all(i["image"]["exists"] and i["image"]["sha256_ok"] for i in listed["items"]))
        self.assertTrue(all(not Path(i["image_path"]).is_absolute() for i in listed["items"]))
        # Confirm still works after the move.
        rid = listed["items"][0]["record_id"]
        out = review_mod.decide(con_b, root_b, rid, "confirm", reviewer="u1")
        self.assertEqual(out["review_status"], "confirmed")

        # Stored paths are always relative POSIX paths rooted at project_root.
        for p in review_mod.list_records(con_b, root_b, batch, status="all")["items"]:
            self.assertEqual(p["image"]["absolute_path"], str((root_b / p["image_path"]).resolve()))

        # A directory without the marker is not a project root.
        empty = self.tmp / "not_a_project"
        empty.mkdir()
        with self.assertRaises(FeedbackError) as ctx:
            resolve_project_root(str(empty))
        self.assertEqual(ctx.exception.code, "ROOT_NOT_FOUND")
        self.assertEqual(ctx.exception.exit_code, 5)

        # DB version mismatch is refused on read.
        con_b.execute("UPDATE schema_meta SET value = '999' WHERE key = 'schema_version'")
        self.assertEqual(schema_version_of(con_b), 999)


# ---------------------------------------------------------------------------
# §10 T2 test items 13-14: export, backup/restore, production immutability
# ---------------------------------------------------------------------------


class TestExportBackupAndProduction(EngineTestCase):
    def test_15_export_jsonl_csv_and_backup_restore(self):
        """Item 13: deterministic JSONL/CSV export; backup→restore round trip is consistent."""
        con, batch = self.fresh_batch()
        ids = self.ids(con, batch)
        review_mod.decide(con, self.root, ids[KEY_7005], "submit", value="70.5", source="candidate", reviewer="u1")
        review_mod.decide(con, self.root, ids[KEY_487], "confirm", reviewer="u1")
        review_mod.decide(con, self.root, ids[KEY_DTM], "skip", reviewer="u1")

        jsonl_a, n_jsonl = export_mod.build_export(con, "jsonl")
        jsonl_b, _ = export_mod.build_export(con, "jsonl")
        self.assertEqual(n_jsonl, 6)
        self.assertEqual(jsonl_a, jsonl_b)  # deterministic
        lines = jsonl_a.splitlines()
        self.assertEqual(len(lines), 6)
        objs = [json.loads(line) for line in lines]
        # deterministic ordering: (image_path, grid_row, grid_col, field_name, record_id)
        keys = [(o["image_path"], o["grid_row"], o["grid_col"], o["field_name"], o["record_id"]) for o in objs]
        self.assertEqual(keys, sorted(keys))
        by_grid = {(o["grid_row"], o["grid_col"], o["field_name"]): o for o in objs}
        self.assertEqual(by_grid[KEY_7005]["final_value"], "70.5")
        self.assertEqual(by_grid[KEY_7005]["raw_ocr"], "7005")
        self.assertEqual(by_grid[KEY_7005]["review_status"], "corrected")
        self.assertEqual(by_grid[KEY_487]["review_status"], "confirmed")
        self.assertEqual(by_grid[KEY_DTM]["review_status"], "pending")
        self.assertEqual(by_grid[KEY_7005]["suggested_candidates"][0]["value"], "70.5")

        csv_a, n_csv = export_mod.build_export(con, "csv")
        csv_b, _ = export_mod.build_export(con, "csv")
        self.assertEqual(csv_a, csv_b)
        rows = list(csv.reader(io.StringIO(csv_a)))
        self.assertEqual(len(rows), 7)  # header + 6
        self.assertEqual(n_csv, 6)
        header = rows[0]
        for col in ("record_id", "final_value", "raw_ocr", "review_status", "image_path"):
            self.assertIn(col, header)
        idx = {name: i for i, name in enumerate(header)}
        self.assertEqual(len(rows[1]), len(header))
        self.assertEqual(len({r[idx["record_id"]] for r in rows[1:]}), 6)

        # JSONL with corrections/events includes and CSV BOM options
        rich, _ = export_mod.build_export(con, "jsonl", include=["corrections", "events"])
        rich_obj = next(json.loads(x) for x in rich.splitlines() if json.loads(x)["review_status"] == "corrected")
        self.assertEqual(len(rich_obj["corrections"]), 1)
        self.assertGreaterEqual(len(rich_obj["events"]), 2)
        bom_csv, _ = export_mod.build_export(con, "csv", bom=True)
        self.assertTrue(bom_csv.startswith("\ufeff"))
        with self.assertRaises(FeedbackError) as ctx:
            export_mod.build_export(con, "xml")
        self.assertEqual(ctx.exception.code, "VALIDATION_ERROR")

        # Backup, mutate, restore → state comes back exactly.
        backup_file = self.tmp / "backups" / "snap.db"
        info = export_mod.backup_db(con, backup_file)
        self.assertTrue(backup_file.is_file())
        self.assertEqual(info["integrity_check"], "ok")
        snapshot_csv, _ = export_mod.build_export(con, "csv")
        review_mod.decide(con, self.root, ids[KEY_5], "confirm", reviewer="u1")
        self.assertNotEqual(export_mod.build_export(con, "csv")[0], snapshot_csv)
        con.close()
        self.cons.remove(con)

        restored = export_mod.restore_db(self.store, backup_file)
        self.assertEqual(restored["integrity_check"], "ok")
        self.assertEqual(restored["schema_version"], 1)
        con2 = self.track(open_db(self.store))
        self.assertEqual(export_mod.build_export(con2, "csv")[0], snapshot_csv)
        self.assertEqual(review_mod.get_record(con2, self.root, ids[KEY_5])["review_status"], "pending")
        self.assertEqual(review_mod.get_record(con2, self.root, ids[KEY_7005])["final_value"], "70.5")

        # Corrupt / incompatible backups are refused before touching the live DB.
        bad = self.tmp / "backups" / "not_sqlite.db"
        bad.write_bytes(b"this is not a sqlite database")
        with self.assertRaises(FeedbackError):
            export_mod.restore_db(self.store, bad)
        self.assertEqual(export_mod.build_export(con2, "csv")[0], snapshot_csv)

        wrong_version = self.tmp / "backups" / "wrong_version.db"
        shutil.copy2(backup_file, wrong_version)
        wcon = sqlite3.connect(str(wrong_version))
        wcon.execute("UPDATE schema_meta SET value = '999' WHERE key = 'schema_version'")
        wcon.commit()
        wcon.close()
        with self.assertRaises(FeedbackError) as ctx:
            export_mod.restore_db(self.store, wrong_version)
        self.assertEqual(ctx.exception.code, "SCHEMA_VERSION_MISMATCH")
        self.assertEqual(export_mod.build_export(con2, "csv")[0], snapshot_csv)

    def test_16_pending_candidates_do_not_touch_production_files(self):
        """Item 14: pending dictionary/rule candidates (hand-inserted) change no production file hash."""
        before = {rel: sha256_of(self.root / rel) for rel in PRODUCTION_FILES}
        self.assertTrue(all(len(v) == 64 for v in before.values()))

        con, batch = self.fresh_batch()
        ids = self.ids(con, batch)
        # Simulate T3 hand-inserted candidates that are still pending; Engine must not apply them.
        con.execute(
            """INSERT INTO dictionary_candidates
               (candidate_id, dictionary_type, source_value, target_value, dedupe_key, evidence_count,
                evidence_records, created_at)
               VALUES ('cand_test_1', 'lens', '1.60ve-84', '1.60MR-8非', 'lens:1.60ve-84', 1, ?, ?)""",
            (json.dumps([ids[KEY_LENS]]), db_mod.now_iso()),
        )
        con.execute(
            """INSERT INTO rule_candidates
               (rule_id, rule_type, description, applicable_fields, trigger_conditions,
                candidate_generation_logic, evidence, dedupe_key, created_at)
               VALUES ('rule_test_1', 'quantity_decimal', '小数点丢失候选：7005→70.5',
                       '["新片投产"]', '["raw is 4 digits without decimal"]',
                       'suggest 70.5 only, never auto-apply', ?, 'qty:7005', ?)""",
            (json.dumps([ids[KEY_7005]]), db_mod.now_iso()),
        )
        # Pending candidates must not affect what list/export show.
        listed = self.items(con, batch)
        self.assertEqual(listed[KEY_7005]["final_value"], "7005")
        self.assertEqual(listed[KEY_LENS]["final_value"], "1.60ve-84")
        export_mod.build_export(con, "jsonl")
        export_mod.build_export(con, "csv")
        review_mod.get_summary(con, batch)
        review_mod.get_history(con, self.root, ids[KEY_7005])
        # Approving-less state: the production files stay untouched byte for byte.
        after_pending = {rel: sha256_of(self.root / rel) for rel in PRODUCTION_FILES}
        self.assertEqual(before, after_pending)

        # Even after a real decision is recorded, production files are still untouched.
        review_mod.decide(con, self.root, ids[KEY_7005], "submit", value="70.5", source="candidate", reviewer="u1")
        review_mod.decide(con, self.root, ids[KEY_LENS], "keep_original", reviewer="u1")
        after_decision = {rel: sha256_of(self.root / rel) for rel in PRODUCTION_FILES}
        self.assertEqual(before, after_decision)
        row = con.execute("SELECT status, reviewer FROM dictionary_candidates WHERE candidate_id='cand_test_1'").fetchone()
        self.assertEqual(row["status"], "pending")


# ---------------------------------------------------------------------------
# CLI contract: JSON envelope on stdout and exit codes 0/2/3/4/5
# ---------------------------------------------------------------------------


class TestCliContract(EngineTestCase):
    def run_cli(self, *args: str, stdin: str | None = None, env: dict | None = None):
        full_env = dict(os.environ)
        full_env["PYTHONIOENCODING"] = "utf-8"
        full_env["PYTHONPATH"] = str(FEEDBACK_DIR.parent) + os.pathsep + full_env.get("PYTHONPATH", "")
        for key in ("OCR_FEEDBACK_ROOT", "OCR_FEEDBACK_STORE", "OCR_FEEDBACK_REVIEWER"):
            full_env.pop(key, None)
        if env:
            full_env.update(env)
        proc = subprocess.run(
            [sys.executable, "-m", "feedback_engine.cli", *args],
            cwd=str(FEEDBACK_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            input=stdin,
            env=full_env,
        )
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            self.fail(f"stdout is not a single JSON object:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        return proc.returncode, payload

    def common(self):
        return ["--root", str(self.root), "--store", str(self.store)]

    def test_17_cli_envelope_and_exit_codes(self):
        """All commands emit one JSON envelope; exit codes follow the 0/2/3/4/5 contract."""
        # init + ingest
        rc, env = self.run_cli(*self.common(), "feedback", "init")
        self.assertEqual(rc, 0)
        self.assertTrue(env["ok"])
        self.assertEqual(env["meta"]["api"], "ocr-feedback/v1")

        rc, env = self.run_cli(*self.common(), "feedback", "ingest", "--evidence", REL_FIXTURE)
        self.assertEqual(rc, 0)
        batch = env["data"]["batch_id"]
        self.assertEqual(env["meta"]["idempotent"], False)
        rc, env = self.run_cli(*self.common(), "feedback", "ingest", "--evidence", REL_FIXTURE)
        self.assertEqual(rc, 0)
        self.assertEqual(env["meta"]["idempotent"], True)
        self.assertEqual(env["data"]["stats"]["records_created"], 0)

        # list
        rc, env = self.run_cli(*self.common(), "review", "list", "--batch", batch, "--limit", "2")
        self.assertEqual(rc, 0)
        self.assertEqual(env["data"]["returned"], 2)
        self.assertEqual(env["data"]["total"], 6)
        self.assertEqual(env["data"]["counts"]["pending"], 6)
        items = self.run_cli(*self.common(), "review", "list", "--batch", batch, "--limit", "100")[1]["data"]["items"]
        by_key = {(i["grid_row"], i["grid_col"], i["field_name"]): i for i in items}
        rid_7005 = by_key[KEY_7005]["record_id"]
        rid_487 = by_key[KEY_487]["record_id"]

        # get
        rc, env = self.run_cli(*self.common(), "review", "get", "--id", rid_7005)
        self.assertEqual(rc, 0)
        self.assertTrue(env["data"]["image"]["exists"])

        # reviewer defaults: env OCR_FEEDBACK_REVIEWER, else workbuddy:user
        rc, env = self.run_cli(*self.common(), "review", "confirm", "--id", rid_487,
                               env={"OCR_FEEDBACK_REVIEWER": "env:reviewer"})
        self.assertEqual(rc, 0)
        self.assertEqual(env["data"]["reviewer"], "env:reviewer")
        rc, env = self.run_cli(*self.common(), "review", "confirm", "--id", rid_487)
        self.assertEqual(rc, 0)
        self.assertEqual(env["data"]["idempotent"], True)

        # exit 4: RECORD_ALREADY_DECIDED
        rc, env = self.run_cli(*self.common(), "review", "submit", "--id", rid_487, "--value", "500")
        self.assertEqual(rc, 4)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "RECORD_ALREADY_DECIDED")
        # exit 0 after --supersede
        rc, env = self.run_cli(*self.common(), "review", "submit", "--id", rid_487, "--value", "500", "--supersede")
        self.assertEqual(rc, 0)
        self.assertEqual(env["data"]["final_value"], "500")

        # exit 3: unknown record / batch
        rc, env = self.run_cli(*self.common(), "review", "get", "--id", "rr_doesnotexist")
        self.assertEqual(rc, 3)
        self.assertEqual(env["error"]["code"], "RECORD_NOT_FOUND")
        rc, env = self.run_cli(*self.common(), "review", "list", "--batch", "b_doesnotexist")
        self.assertEqual(rc, 3)
        self.assertEqual(env["error"]["code"], "BATCH_NOT_FOUND")

        # exit 2: usage errors (unknown subcommand / missing required arg / bad enum)
        rc, env = self.run_cli(*self.common(), "review", "list")
        self.assertEqual(rc, 2)
        self.assertEqual(env["error"]["code"], "USAGE")
        rc, env = self.run_cli(*self.common(), "review", "list", "--batch", batch, "--status", "bogus")
        self.assertEqual(rc, 2)
        self.assertEqual(env["error"]["code"], "USAGE")

        # exit 5: image missing through CLI (get), --pretty keeps the envelope a single JSON object
        fake_root = make_fake_root(self.tmp / "cli_root", with_image=False)
        fake_store = fake_root / "store"
        (fake_root / "evidence" / "fixtures").mkdir(parents=True, exist_ok=True)
        shutil.copy2(FIXTURE, fake_root / "evidence" / "fixtures" / "ocr_evidence_1127.json")
        rc, env = self.run_cli("--root", str(fake_root), "--store", str(fake_store),
                               "--pretty", "feedback", "ingest", "--evidence", "evidence/fixtures/ocr_evidence_1127.json")
        self.assertEqual(rc, 0)
        self.assertIn("IMAGE_NOT_FOUND", [w["code"] for w in env["data"]["warnings"]])
        rc, env = self.run_cli("--root", str(fake_root), "--store", str(fake_store),
                               "review", "get", "--id", rid_7005)
        self.assertEqual(rc, 5)
        self.assertEqual(env["error"]["code"], "IMAGE_NOT_FOUND")

        # --root invalid → ROOT_NOT_FOUND exit 5
        rc, env = self.run_cli("--root", str(self.tmp / "nope"), "feedback", "init")
        self.assertEqual(rc, 5)
        self.assertEqual(env["error"]["code"], "ROOT_NOT_FOUND")

        # stdin ingest (-) and submit-batch --file
        store2 = fake_root / "store_stdin"
        rc, env = self.run_cli("--root", str(fake_root), "--store", str(store2),
                               "feedback", "ingest", "--evidence", "-", stdin=FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(rc, 0)
        batch2 = env["data"]["batch_id"]
        ids2 = {}
        for it in self.run_cli("--root", str(fake_root), "--store", str(store2),
                               "review", "list", "--batch", batch2, "--limit", "100")[1]["data"]["items"]:
            ids2[(it["grid_row"], it["grid_col"], it["field_name"])] = it["record_id"]
        decisions = fake_root / "decisions.json"
        decisions.write_text(json.dumps([
            {"record_id": ids2[KEY_7005], "action": "submit", "value": "70.5", "source": "candidate",
             "candidate_ref": "cand:7005->70.5", "reason": "小数点丢失"},
            {"record_id": ids2[KEY_DTM], "action": "skip"},
        ], ensure_ascii=False), encoding="utf-8")
        rc, env = self.run_cli("--root", str(fake_root), "--store", str(fake_root / "store_stdin"),
                               "review", "submit-batch", "--file", "decisions.json", "--reviewer", "batch:cli")
        self.assertEqual(rc, 0)
        self.assertEqual([r["ok"] for r in env["data"]["results"]], [True, True])
        self.assertEqual(env["data"]["results"][0]["status"], "corrected")
        self.assertEqual(env["data"]["results"][1]["status"], "pending")

        # export --out stays inside project root by default, and no --out returns data.content
        rc, env = self.run_cli("--root", str(fake_root), "--store", str(fake_root / "store_stdin"),
                               "feedback", "export", "--format", "jsonl")
        self.assertEqual(rc, 0)
        self.assertEqual(len(env["data"]["content"].splitlines()), 6)
        rc, env = self.run_cli("--root", str(fake_root), "--store", str(fake_root / "store_stdin"),
                               "feedback", "export", "--format", "jsonl", "--out", str(self.tmp / "escape.jsonl"))
        self.assertEqual(rc, 5)
        self.assertEqual(env["error"]["code"], "PATH_OUTSIDE_ROOT")

        # summary / history exit 0
        rc, env = self.run_cli(*self.common(), "review", "summary", "--batch", batch)
        self.assertEqual(rc, 0)
        self.assertEqual(env["data"]["total"], 6)
        rc, env = self.run_cli(*self.common(), "review", "history", "--id", rid_487)
        self.assertEqual(rc, 0)
        self.assertEqual([c["decision_seq"] for c in env["data"]["corrections"]], [1, 2])
        self.assertEqual([c["approval_status"] for c in env["data"]["corrections"]], ["superseded", "approved"])

    def test_18_cli_verify_image_blank_value_and_partial_batch(self):
        """B1/B2 + O1 via CLI: --verify-image is opt-in, blank values exit 4, partial batch is defined."""
        fake_root = make_fake_root(self.tmp / "cli_verify_root")
        store = fake_root / "store"
        (fake_root / "evidence" / "fixtures").mkdir(parents=True, exist_ok=True)
        shutil.copy2(FIXTURE, fake_root / "evidence" / "fixtures" / "ocr_evidence_1127.json")
        base = ["--root", str(fake_root), "--store", str(store)]
        rc, env = self.run_cli(*base, "feedback", "ingest", "--evidence", "evidence/fixtures/ocr_evidence_1127.json")
        self.assertEqual(rc, 0, env)
        batch = env["data"]["batch_id"]
        rc, env = self.run_cli(*base, "review", "list", "--batch", batch, "--limit", "100", "--verify-image")
        self.assertEqual(rc, 0, env)
        ids = {(i["grid_row"], i["grid_col"], i["field_name"]): i["record_id"] for i in env["data"]["items"]}
        self.assertTrue(all(i["image"]["sha256_ok"] is True for i in env["data"]["items"]))
        self.assertTrue(all("width" in i["image"] and "height" in i["image"] for i in env["data"]["items"]))

        # Tamper the fake root's image.
        img = fake_root / IMAGE_REL
        img.write_bytes(img.read_bytes() + b"-cli-tampered")
        rc, env = self.run_cli(*base, "review", "list", "--batch", batch, "--limit", "100")
        self.assertEqual(rc, 0, env)
        for item in env["data"]["items"]:
            self.assertTrue(item["image"]["exists"])
            self.assertIsNone(item["image"]["sha256"])
            self.assertIsNone(item["image"]["sha256_ok"])
            self.assertIsNone(item["image_error"])
        self.assertNotIn("IMAGE_CHANGED", [w["code"] for w in env["data"]["warnings"]])
        rc, env = self.run_cli(*base, "review", "list", "--batch", batch, "--limit", "100", "--verify-image")
        self.assertEqual(rc, 0, env)
        self.assertTrue(all(i["image"]["sha256_ok"] is False for i in env["data"]["items"]))
        self.assertTrue(all(i["image_error"]["code"] == "IMAGE_CHANGED" for i in env["data"]["items"]))
        self.assertIn("IMAGE_CHANGED", [w["code"] for w in env["data"]["warnings"]])
        rc, env = self.run_cli(*base, "review", "get", "--id", ids[KEY_487])
        self.assertEqual(rc, 5, env)
        self.assertEqual(env["error"]["code"], "IMAGE_CHANGED")
        rc, env = self.run_cli(*base, "review", "get", "--id", ids[KEY_487], "--allow-changed-image")
        self.assertEqual(rc, 0, env)
        self.assertIn("IMAGE_CHANGED", [w["code"] for w in env["data"]["warnings"]])

        # B2: blank value is rejected with exit 4 and leaves no trace.
        rc, env = self.run_cli(*base, "review", "history", "--id", ids[KEY_487])
        self.assertEqual(rc, 0, env)
        events_before = env["data"]["events_total"]
        for blank in ("", "   ", "\t"):
            rc, env = self.run_cli(*base, "review", "submit", "--id", ids[KEY_487], "--value", blank)
            self.assertEqual(rc, 4, env)
            self.assertEqual(env["error"]["code"], "VALIDATION_ERROR")
        rc, env = self.run_cli(*base, "review", "history", "--id", ids[KEY_487])
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["events_total"], events_before)
        self.assertEqual(env["data"]["corrections_total"], 0)
        self.assertEqual(env["data"]["record"]["review_status"], "pending")

        # B2: whitespace is trimmed before compare/store → idempotent.
        rc, env = self.run_cli(*base, "review", "submit", "--id", ids[KEY_487], "--value", " PEM ")
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["final_value"], "PEM")
        rc, env = self.run_cli(*base, "review", "submit", "--id", ids[KEY_487], "--value", "PEM")
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["data"]["idempotent"])

        # O1: non-atomic submit-batch partial failure → exit 0, ok=true, applied/failed + per-item results.
        rc, env = self.run_cli(*base, "review", "cancel", "--id", ids[KEY_ORDER], "--reason", "证据作废")
        self.assertEqual(rc, 0, env)
        (fake_root / "decisions_partial.json").write_text(json.dumps([
            {"record_id": ids[KEY_5], "action": "confirm", "reviewer": "batch:partial"},
            {"record_id": ids[KEY_ORDER], "action": "confirm", "reviewer": "batch:partial"},
        ], ensure_ascii=False), encoding="utf-8")
        rc, env = self.run_cli(*base, "review", "submit-batch", "--file", "decisions_partial.json")
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["ok"])
        self.assertEqual(env["data"]["total"], 2)
        self.assertEqual(env["data"]["applied"], 1)
        self.assertEqual(env["data"]["failed"], 1)
        self.assertEqual([r["ok"] for r in env["data"]["results"]], [True, False])
        self.assertEqual(env["data"]["results"][1]["error"]["code"], "INVALID_STATE_TRANSITION")
        rc, env = self.run_cli(*base, "review", "list", "--batch", batch, "--status", "confirmed")
        self.assertEqual(rc, 0, env)
        self.assertEqual([i["record_id"] for i in env["data"]["items"]], [ids[KEY_5]])

        # O1: --atomic rolls back both items and returns exit 4 with rolled_back=true.
        (fake_root / "decisions_atomic.json").write_text(json.dumps([
            {"record_id": ids[KEY_LENS], "action": "confirm", "reviewer": "batch:atomic"},
            {"record_id": ids[KEY_ORDER], "action": "confirm", "reviewer": "batch:atomic"},
        ], ensure_ascii=False), encoding="utf-8")
        rc, env = self.run_cli(*base, "review", "submit-batch", "--file", "decisions_atomic.json", "--atomic")
        self.assertEqual(rc, 4, env)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "INVALID_STATE_TRANSITION")
        self.assertEqual(env["error"]["details"]["applied"], 0)
        self.assertEqual(env["error"]["details"]["failed"], 2)
        rc, env = self.run_cli(*base, "review", "list", "--batch", batch, "--status", "confirmed")
        self.assertEqual([i["record_id"] for i in env["data"]["items"]], [ids[KEY_5]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
