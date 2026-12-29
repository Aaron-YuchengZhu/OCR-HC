"""Independent black-box acceptance tests for the T2 Feedback Engine.

Scope: T1_架构设计.md §3 (data model / state machine), §5 (interface & error
codes), §10 T2 scope and acceptance.

Rules honoured by this file:
- The Engine is exercised ONLY through its CLI subprocess
  (``python -m feedback_engine.cli``).  Nothing from ``feedback_engine`` is
  imported, not even for constants.
- Every test builds its own project root, image, evidence JSON and SQLite
  store inside a fresh temporary directory.
- Direct SQLite access is used only to prove DB-level invariants (immutable
  raw_ocr trigger, persisted rows) — never to write review data.

Run from ``experiments/ocr_feedback``:
    python -m unittest discover -s tests -p "test_t2_acceptance.py" -v
or:
    python tests/test_t2_acceptance.py
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
import uuid
from pathlib import Path

FEEDBACK_DIR = Path(__file__).resolve().parents[1]
CLI_CWD = FEEDBACK_DIR
API = "ocr-feedback/v1"
# Some machines map the system temp folder to a location whose ACLs reject
# nested directories.  Keep acceptance temp trees beside the tests instead
# (same workspace, cleaned up after every test).
TMP_BASE = FEEDBACK_DIR / "_t2_accept_tmp"

IMAGE_REL = "data/source/验收测试/boardA.jpg"
EVIDENCE_REL = "experiments/ocr_feedback/evidence/acceptance_ev1.json"

KEY_7005 = (2, 3, "新片投产")
KEY_487 = (6, 3, "新片投产")
KEY_5 = (6, 9, "加硬报废")
KEY_DTM = (6, 2, "加工要求")
KEY_LENS = (1, 1, "镜片种类")
KEY_ORDER = (7, 0, "订单编号")
KEY_HEADER = (0, 0, "表头.记录人")
ALL_KEYS = [KEY_7005, KEY_487, KEY_5, KEY_DTM, KEY_LENS, KEY_ORDER, KEY_HEADER]
TOTAL_RECORDS = len(ALL_KEYS)
EXPORT_ORDER = sorted(ALL_KEYS, key=lambda k: (k[0], k[1], k[2]))  # grid_row, grid_col, field


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _views(texts, nums=None, confs=None):
    names = ["view_0", "view_1", "view_2", "tight_view_0", "tight_view_1", "tight_view_2"]
    out = []
    for i, text in enumerate(texts):
        out.append(
            {
                "view": names[i],
                "text": text,
                "num": None if nums is None else nums[i],
                "conf": None if confs is None else confs[i],
                "source": "normal" if i < 3 else "tight_crop",
            }
        )
    return out


class AcceptanceBase(unittest.TestCase):
    maxDiff = None

    # ------------------------------------------------------------------ setup
    def setUp(self):
        TMP_BASE.mkdir(parents=True, exist_ok=True)
        # NOTE: tempfile.mkdtemp passes mode 0o700, which on this Windows host
        # yields a directory that rejects nested directories (WinError 5).
        # A plain mkdir with the default mode works everywhere.
        self.tmp = TMP_BASE / ("ocrfb_t2_accept_" + uuid.uuid4().hex[:12])
        self.tmp.mkdir()
        self.addCleanup(self._cleanup_tmp)
        self.root = self.tmp / "project"
        self.store = self.tmp / "store"
        self._make_root(self.root)
        self.img_bytes = b"FAKE-JPEG-BYTES-FOR-T2-ACCEPTANCE-TEST-0001"
        self.img_path = self.root / IMAGE_REL
        self.img_path.parent.mkdir(parents=True, exist_ok=True)
        self.img_path.write_bytes(self.img_bytes)
        self.img_sha = sha256_bytes(self.img_bytes)
        self.evidence = self._build_evidence()
        self._write_json(self.root / EVIDENCE_REL, self.evidence)

    def _cleanup_tmp(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        try:
            TMP_BASE.rmdir()
        except OSError:
            pass

    def _make_root(self, root: Path) -> None:
        marker = root / "production" / "加硬表识别" / "scripts" / "recognize.py"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("# acceptance-test root marker\n", encoding="utf-8")

    def _write_json(self, path: Path, obj) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")

    def _record(self, row, col, field, ftype, raw, conf, agree, views,
                flags=None, suggested=None, original=None, rule=None,
                views_source="baseline"):
        rec = {
            "image_rel_path": IMAGE_REL,
            "grid_row": row,
            "grid_col": col,
            "field_name": field,
            "field_type": ftype,
            "raw_ocr": raw,
            "original_value": raw if original is None else original,
            "rule_value": rule,
            "confidence": conf,
            "agree": agree,
            "business_rule_flags": flags or [],
            "suggested_candidates": suggested or [],
        }
        if views is None:
            rec["views"] = None
            rec["views_source"] = "unavailable"
        else:
            rec["views"] = views
            rec["views_source"] = views_source
        return rec

    def _build_evidence(self):
        r7005 = self._record(
            2, 3, "新片投产", "number", "7005", 0.99, 0,
            _views(
                ["7005", "7005", "27005", "7OD5", "7OD5", "7005"],
                nums=[7005.0, 7005.0, 27005.0, None, None, None],
                confs=[0.97, 0.95, 0.85, 0.80, 0.78, 0.96],
            ),
            flags=[
                {"code": "QTY_OUT_OF_RANGE", "message": "新片投产 7005 超出单票合理范围（待业务确认）", "detail": {"raw": "7005"}},
                {"code": "QTY_FORMAT_INVALID", "message": "数量小数部分不是 .5 或整数", "detail": {"raw": "7005"}},
                {"code": "VIEW_CONFLICT", "message": "六视图文本不一致", "detail": {"distinct": 3}},
            ],
            suggested=[{"value": "70.5", "reason": "小数点丢失候选（待业务确认，不自动改值）", "source": "pending_rule"}],
        )
        r487 = self._record(
            6, 3, "新片投产", "number", "487", 0.9959, 1,
            _views(["487"] * 6, nums=[487.0, 487.0, 487.0, None, None, None],
                   confs=[0.9959, 0.9887, 0.9914, 0.9998, 0.9984, 0.9943]),
        )
        r5 = self._record(
            6, 9, "加硬报废", "number", "5", 0.9963, 1,
            _views(["5"] * 6, nums=[5.0, 5.0, 5.0, None, None, None],
                   confs=[0.9963, 0.9959, 0.9203, 0.991, 0.9986, 0.8178]),
        )
        rdtm = self._record(
            6, 2, "加工要求", "text", "Dtm", 0.99, 1,
            _views(["Dtm"] * 6, confs=[0.99, 0.95, 0.94, 0.98, 0.92, 0.97]),
            flags=[{"code": "PROCESS_NO_MATCH", "message": "加工缩写 Dtm 未命中规范加工要求集合"}],
            suggested=[{"value": "PEM", "reason": "加工缩写规范化候选（仅建议，不自动改值）", "source": "pending_rule"}],
        )
        rlens = self._record(
            1, 1, "镜片种类", "text", "1.60ve-84", 0.99, 0,
            _views(
                ["1：60yee-8412", "1:60yee-8412", "1.60ve-84", "1:60pee -842", "1:6oyee -84", "1.60-84"],
                confs=[0.91, 0.90, 0.99, 0.88, 0.87, 0.95],
            ),
            flags=[{"code": "VIEW_CONFLICT", "message": "六视图文本不一致", "detail": {"distinct": 6}}],
            suggested=[{"value": "1.60MR-8非", "reason": "镜片类型规范化候选（仅建议，不自动改值）", "source": "pending_rule"}],
        )
        rorder = self._record(
            7, 0, "订单编号", "text", "J0P2611039", 0.98, 1,
            _views(["J0P2611039"] * 6, confs=[0.97, 0.96, 0.98, 0.95, 0.94, 0.93]),
        )
        rheader = self._record(
            0, 0, "表头.记录人", "header", "张三", 0.9, 1, None,
        )
        return {
            "schema": "ocr_evidence/v1",
            "generated_at": "2026-12-16T13:00:00+08:00",
            "source_dir": "data/source/验收测试",
            "output_dir": "runs/acceptance_test",
            "recognize_sha256": None,
            "ocr_engine": "fixture:acceptance-t2",
            "images": [
                {"rel_path": IMAGE_REL, "sha256": self.img_sha, "width": 100, "height": 200, "kind": "hard"}
            ],
            "records": [r7005, r487, r5, rdtm, rlens, rorder, rheader],
        }

    # ------------------------------------------------------------- CLI helper
    def cli(self, *args, root="__default__", store="__default__", cwd=None,
            env_extra=None, stdin=None):
        """Run the CLI as a subprocess and require a single JSON object on stdout."""
        cmd = [sys.executable, "-m", "feedback_engine.cli"]
        if root != "__omit__":
            cmd += ["--root", str(self.root if root == "__default__" else root)]
        if store != "__omit__":
            cmd += ["--store", str(self.store if store == "__default__" else store)]
        cmd += [str(a) for a in args]
        env = dict(os.environ)
        for key in ("OCR_FEEDBACK_ROOT", "OCR_FEEDBACK_STORE", "OCR_FEEDBACK_REVIEWER"):
            env.pop(key, None)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = str(FEEDBACK_DIR) + os.pathsep + env.get("PYTHONPATH", "")
        if env_extra:
            env.update(env_extra)
        proc = subprocess.run(
            cmd,
            cwd=str(cwd or CLI_CWD),
            capture_output=True,
            text=True,
            encoding="utf-8",
            input=stdin,
            env=env,
            timeout=120,
        )
        stdout = proc.stdout.strip()
        try:
            payload = json.loads(stdout)
        except Exception as exc:  # noqa: BLE001
            self.fail(
                f"stdout is not a single JSON object ({exc})\nCMD: {cmd}\n"
                f"RC: {proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        self.assertIsInstance(payload, dict, f"stdout JSON is not an object: {cmd}")
        self.assertIn("ok", payload, f"envelope missing 'ok': {cmd}")
        self.assertEqual(payload.get("meta", {}).get("api"), API, f"bad meta.api: {cmd}")
        if payload["ok"]:
            self.assertIn("data", payload)
        else:
            err = payload.get("error")
            self.assertIsInstance(err, dict, f"error envelope malformed: {cmd}")
            self.assertIsInstance(err.get("code"), str)
            self.assertTrue(err.get("code"))
            self.assertIsInstance(err.get("message"), str)
            self.assertTrue(err.get("message"))
            self.assertIsInstance(err.get("details"), dict)
        return proc.returncode, payload, proc

    # ------------------------------------------------------------ flow helpers
    def init_db(self):
        rc, env, _ = self.cli("feedback", "init")
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["ok"])
        return env

    def ingest(self, evidence_rel=EVIDENCE_REL, name=None, evidence_obj=None):
        rel = evidence_rel
        if evidence_obj is not None:
            rel = name or "experiments/ocr_feedback/evidence/acceptance_tmp.json"
            self._write_json(self.root / rel, evidence_obj)
        rc, env, _ = self.cli("feedback", "ingest", "--evidence", rel)
        return rc, env

    def setup_ingested(self):
        self.init_db()
        rc, env = self.ingest()
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["ok"])
        batch = env["data"]["batch_id"]
        self.assertEqual(env["data"]["stats"]["records_created"], TOTAL_RECORDS)
        return batch

    def list_pending(self, batch, extra=()):
        rc, env, _ = self.cli("review", "list", "--batch", batch, "--limit", "100", *extra)
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["ok"])
        return env["data"]

    def items_by_key(self, batch, status=None):
        data = self.list_pending(batch, extra=("--status", status) if status else ())
        items = {(i["grid_row"], i["grid_col"], i["field_name"]): i for i in data["items"]}
        self.assertEqual(len(items), len(data["items"]), "duplicate item identity in list")
        return data, items

    def rid(self, batch, key):
        _, items = self.items_by_key(batch)
        self.assertIn(key, items, f"missing record {key}")
        return items[key]["record_id"]

    def history(self, rid):
        rc, env, _ = self.cli("review", "history", "--id", rid)
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["ok"])
        return env["data"]

    def get(self, rid):
        return self.cli("review", "get", "--id", rid)

    def db_path(self):
        return self.store / "feedback.db"

    def raw_db(self):
        return sqlite3.connect(str(self.db_path()))

    def warning_codes(self, env):
        codes = []
        data = env.get("data") or {}
        meta = env.get("meta") or {}
        for container in (data.get("warnings"), meta.get("warnings"), [data.get("warning")]):
            if isinstance(container, list):
                for w in container:
                    if isinstance(w, dict) and w.get("code"):
                        codes.append(w["code"])
        return codes


class TestEnqueueAndDisplay(AcceptanceBase):
    def test_01_high_confidence_rule_conflict_enqueued_and_display(self):
        """High-confidence records with business-rule conflicts still enter the queue;
        multi-view conflicts are stored/displayed; 7005->70.5 stays a suggestion;
        legal values are not rewritten."""
        batch = self.setup_ingested()

        data, items = self.items_by_key(batch)
        self.assertEqual(data["total"], TOTAL_RECORDS)
        self.assertEqual(data["returned"], TOTAL_RECORDS)
        self.assertEqual(data["counts"]["pending"], TOTAL_RECORDS)
        self.assertEqual(data["status_filter"], ["pending"])
        for key in ALL_KEYS:
            self.assertIn(key, items)
            self.assertEqual(items[key]["review_status"], "pending")
            self.assertIsNone(items[key]["human_corrected_value"])
            self.assertEqual(items[key]["decision_seq"], 0)
            self.assertIsNone(items[key]["reviewed_at"])

        # 1) High confidence (0.99) but business-rule conflict -> still pending.
        i7005 = items[KEY_7005]
        self.assertGreaterEqual(i7005["confidence"], 0.99)
        self.assertEqual(i7005["review_status"], "pending")
        flag_codes = {f["code"] for f in i7005["business_rule_flags"]}
        self.assertIn("QTY_OUT_OF_RANGE", flag_codes)
        self.assertIn("QTY_FORMAT_INVALID", flag_codes)
        self.assertIn("VIEW_CONFLICT", flag_codes)

        i_lens = items[KEY_LENS]
        self.assertGreaterEqual(i_lens["confidence"], 0.99)
        self.assertEqual(i_lens["review_status"], "pending")
        self.assertIn("VIEW_CONFLICT", {f["code"] for f in i_lens["business_rule_flags"]})

        i_dtm = items[KEY_DTM]
        self.assertGreaterEqual(i_dtm["confidence"], 0.99)
        self.assertEqual(i_dtm["review_status"], "pending")
        self.assertIn("PROCESS_NO_MATCH", {f["code"] for f in i_dtm["business_rule_flags"]})

        # 2) Multi-view conflict stored verbatim and displayed.
        self.assertEqual(i7005["views_source"], "baseline")
        self.assertEqual(len(i7005["six_view_candidates"]), 6)
        texts_7005 = [v["text"] for v in i7005["six_view_candidates"]]
        self.assertEqual(texts_7005, ["7005", "7005", "27005", "7OD5", "7OD5", "7005"])
        self.assertEqual(i7005["agree"], 0)
        self.assertEqual(i7005["six_view_candidates"][2]["num"], 27005.0)
        lens_texts = [v["text"] for v in i_lens["six_view_candidates"]]
        self.assertEqual(len(lens_texts), 6)
        self.assertGreaterEqual(len(set(lens_texts)), 2)
        self.assertEqual(i_lens["agree"], 0)

        # Missing views are explicitly unavailable, never invented.
        i_header = items[KEY_HEADER]
        self.assertEqual(i_header["views_source"], "unavailable")
        self.assertIsNone(i_header["six_view_candidates"])
        self.assertEqual(i_header["field_type"], "header")

        # 3) 7005 -> 70.5 only as a suggested candidate; final_value untouched.
        self.assertEqual(i7005["raw_ocr"], "7005")
        self.assertEqual(i7005["original_value"], "7005")
        self.assertIsNone(i7005["rule_value"])
        self.assertEqual(i7005["final_value"], "7005")
        self.assertEqual([c["value"] for c in i7005["suggested_candidates"]], ["70.5"])
        self.assertNotEqual(i7005["final_value"], "70.5")
        self.assertEqual(i7005["review_status"], "pending")

        # 4) Legal values are not mis-rewritten and carry no suggestions.
        for key, expected in ((KEY_487, "487"), (KEY_5, "5"), (KEY_ORDER, "J0P2611039")):
            item = items[key]
            self.assertEqual(item["final_value"], expected, key)
            self.assertEqual(item["original_value"], expected, key)
            self.assertEqual(item["raw_ocr"], expected, key)
            self.assertEqual(item["suggested_candidates"], [], key)
            self.assertEqual(item["business_rule_flags"], [], key)
            self.assertEqual(item["review_status"], "pending", key)
            self.assertEqual(item["agree"], 1, key)

        # review get returns the same display fields plus resolved image info.
        rc, env, _ = self.get(i7005["record_id"])
        self.assertEqual(rc, 0, env)
        rec = env["data"]
        self.assertEqual(rec["record_id"], i7005["record_id"])
        self.assertEqual(rec["final_value"], "7005")
        self.assertEqual(rec["suggested_candidates"][0]["value"], "70.5")
        self.assertEqual(len(rec["six_view_candidates"]), 6)
        self.assertTrue(rec["image"]["exists"])
        self.assertTrue(rec["image"]["sha256_ok"])
        self.assertEqual(rec["image"]["path"], IMAGE_REL)
        self.assertEqual(rec["image"]["expected_sha256"], self.img_sha)


class TestDecisionsPersistenceAndHistory(AcceptanceBase):
    def test_02_confirm_and_correct_persist_across_db_reopen(self):
        batch = self.setup_ingested()
        rid487 = self.rid(batch, KEY_487)
        rid7005 = self.rid(batch, KEY_7005)
        ridlens = self.rid(batch, KEY_LENS)
        riddtm = self.rid(batch, KEY_DTM)

        # confirm: keeps final_value, records human_corrected_value.
        rc, env, _ = self.cli(
            "review", "confirm", "--id", rid487, "--reviewer", "tester-a", "--reason", "核对无误"
        )
        self.assertEqual(rc, 0, env)
        d = env["data"]
        self.assertFalse(env["meta"].get("idempotent"))
        self.assertEqual(d["review_status"], "confirmed")
        self.assertEqual(d["final_value"], "487")
        self.assertEqual(d["human_corrected_value"], "487")
        self.assertEqual(d["correction_type"], "none")
        self.assertEqual(d["decision_seq"], 1)
        self.assertEqual(d["reviewer"], "tester-a")

        # submit a suggested candidate -> corrected / adopt_candidate.
        rc, env, _ = self.cli(
            "review", "submit", "--id", rid7005, "--value", "70.5",
            "--source", "candidate", "--candidate-ref", "suggested_candidates[0]",
            "--reviewer", "tester-a", "--reason", "小数点丢失",
        )
        self.assertEqual(rc, 0, env)
        d = env["data"]
        self.assertEqual(d["review_status"], "corrected")
        self.assertEqual(d["final_value"], "70.5")
        self.assertEqual(d["human_corrected_value"], "70.5")
        self.assertEqual(d["correction_type"], "adopt_candidate")
        self.assertEqual(d["decision_seq"], 1)
        self.assertTrue(d["correction_id"].startswith("cr_"))

        # manual input correction.
        rc, env, _ = self.cli(
            "review", "submit", "--id", ridlens, "--value", "1.60MR-8非",
            "--reviewer", "tester-b", "--reason", "人工判定镜片种类",
        )
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "corrected")
        self.assertEqual(env["data"]["final_value"], "1.60MR-8非")
        self.assertEqual(env["data"]["correction_type"], "manual_input")

        # keep-original: final falls back to original_value.
        rc, env, _ = self.cli(
            "review", "keep-original", "--id", riddtm, "--reviewer", "tester-a", "--reason", "保留 OCR 原值"
        )
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "keep_original")
        self.assertEqual(env["data"]["final_value"], "Dtm")
        self.assertEqual(env["data"]["human_corrected_value"], "Dtm")
        self.assertEqual(env["data"]["correction_type"], "none")

        # Reopen from a brand-new subprocess: values persist.
        rc, env, _ = self.get(rid7005)
        self.assertEqual(rc, 0, env)
        rec = env["data"]
        self.assertEqual(rec["review_status"], "corrected")
        self.assertEqual(rec["final_value"], "70.5")
        self.assertEqual(rec["human_corrected_value"], "70.5")
        self.assertEqual(rec["raw_ocr"], "7005")
        self.assertEqual(rec["original_value"], "7005")
        self.assertEqual(rec["decision_seq"], 1)
        self.assertEqual(rec["reviewer"], "tester-a")

        rc, env, _ = self.get(rid487)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "confirmed")
        self.assertEqual(env["data"]["final_value"], "487")
        self.assertEqual(env["data"]["human_corrected_value"], "487")

        # Read the SQLite file directly (fresh connection) to prove it is on disk.
        con = self.raw_db()
        try:
            row = con.execute(
                "SELECT review_status, raw_ocr, original_value, final_value, human_corrected_value, decision_seq "
                "FROM review_records WHERE record_id=?",
                (rid7005,),
            ).fetchone()
        finally:
            con.close()
        self.assertEqual(row, ("corrected", "7005", "7005", "70.5", "70.5", 1))

        # History for the corrected record carries the snapshot and candidate source.
        hist = self.history(rid7005)
        self.assertEqual(hist["record"]["raw_ocr"], "7005")
        self.assertEqual(hist["corrections_total"], 1)
        c = hist["corrections"][0]
        self.assertEqual(c["decision_seq"], 1)
        self.assertEqual(c["raw_ocr"], "7005")
        self.assertEqual(c["previous_value"], "7005")
        self.assertEqual(c["corrected_value"], "70.5")
        self.assertEqual(c["action"], "adopt_candidate")
        self.assertEqual(c["approval_status"], "approved")
        self.assertEqual(c["reviewer"], "tester-a")
        self.assertEqual(c["candidate_source"], "suggested_candidates[0]")

    def test_03_raw_ocr_immutable_and_append_only_audit(self):
        batch = self.setup_ingested()
        rid = self.rid(batch, KEY_7005)

        con = self.raw_db()
        try:
            # Direct SQL attempts to rewrite identity / immutable OCR fields must fail.
            for sql, params in (
                ("UPDATE review_records SET raw_ocr='9999' WHERE record_id=?", (rid,)),
                ("UPDATE review_records SET original_value='9999' WHERE record_id=?", (rid,)),
                ("UPDATE review_records SET rule_value='9999' WHERE record_id=?", (rid,)),
                ("UPDATE review_records SET record_id='rr_x' WHERE record_id=?", (rid,)),
                ("UPDATE review_records SET content_sha256='deadbeef' WHERE record_id=?", (rid,)),
            ):
                with self.assertRaises(sqlite3.DatabaseError, msg=sql) as ctx:
                    con.execute(sql, params)
                self.assertIn("IMMUTABLE_FIELD", str(ctx.exception), sql)
                con.rollback()
            row = con.execute(
                "SELECT raw_ocr, original_value, rule_value, record_id FROM review_records WHERE record_id=?",
                (rid,),
            ).fetchone()
            self.assertEqual(row, ("7005", "7005", None, rid))
        finally:
            con.close()

        # A human correction never alters raw_ocr; it is snapshotted into corrections.
        rc, env, _ = self.cli("review", "submit", "--id", rid, "--value", "70.5", "--reviewer", "tester-a")
        self.assertEqual(rc, 0, env)
        rc, env, _ = self.get(rid)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["raw_ocr"], "7005")
        self.assertEqual(env["data"]["original_value"], "7005")
        self.assertEqual(env["data"]["final_value"], "70.5")

        con = self.raw_db()
        try:
            row = con.execute(
                "SELECT raw_ocr, original_value FROM review_records WHERE record_id=?", (rid,)
            ).fetchone()
            self.assertEqual(row, ("7005", "7005"))
            crow = con.execute(
                "SELECT raw_ocr, previous_value, corrected_value, approval_status FROM correction_records "
                "WHERE record_id=? ORDER BY decision_seq",
                (rid,),
            ).fetchone()
            self.assertEqual(crow, ("7005", "7005", "70.5", "approved"))
            # Correction audit rows are append-only.
            with self.assertRaises(sqlite3.DatabaseError) as ctx:
                con.execute("UPDATE correction_records SET corrected_value='x' WHERE record_id=?", (rid,))
            self.assertIn("IMMUTABLE_FIELD", str(ctx.exception))
            con.rollback()
            with self.assertRaises(sqlite3.DatabaseError) as ctx:
                con.execute("DELETE FROM correction_records WHERE record_id=?", (rid,))
            self.assertIn("APPEND_ONLY", str(ctx.exception))
            con.rollback()
        finally:
            con.close()

    def test_04_idempotent_repeat_conflict_without_supersede_and_full_history(self):
        batch = self.setup_ingested()
        rid = self.rid(batch, KEY_7005)

        # First decision: pending -> corrected.
        rc, env, _ = self.cli(
            "review", "submit", "--id", rid, "--value", "70.5", "--reviewer", "alice", "--reason", "first"
        )
        self.assertEqual(rc, 0, env)
        self.assertFalse(env["meta"].get("idempotent"))
        self.assertEqual(env["data"]["decision_seq"], 1)
        self.assertEqual(env["data"]["review_status"], "corrected")
        h1 = self.history(rid)
        events_after_first = h1["events_total"]
        self.assertEqual(h1["corrections_total"], 1)

        # Same submission again -> idempotent, no duplicate CorrectionRecord / event.
        rc, env, _ = self.cli(
            "review", "submit", "--id", rid, "--value", "70.5", "--reviewer", "alice", "--reason", "first"
        )
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["ok"])
        self.assertTrue(env["meta"].get("idempotent"))
        self.assertTrue(env["data"].get("idempotent"))
        self.assertEqual(env["data"]["decision_seq"], 1)
        self.assertEqual(env["data"]["review_status"], "corrected")
        h2 = self.history(rid)
        self.assertEqual(h2["corrections_total"], 1)
        self.assertEqual(h2["events_total"], events_after_first)
        self.assertEqual(h2["record"]["final_value"], "70.5")

        # Different value without --supersede -> RECORD_ALREADY_DECIDED, exit 4, nothing changed.
        rc, env, _ = self.cli(
            "review", "submit", "--id", rid, "--value", "80", "--reviewer", "bob", "--reason", "改判"
        )
        self.assertEqual(rc, 4, env)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "RECORD_ALREADY_DECIDED")
        h3 = self.history(rid)
        self.assertEqual(h3["corrections_total"], 1)
        self.assertEqual(h3["record"]["review_status"], "corrected")
        self.assertEqual(h3["record"]["final_value"], "70.5")
        self.assertEqual(h3["record"]["decision_seq"], 1)

        # With --supersede -> new version, old correction marked superseded, history intact.
        rc, env, _ = self.cli(
            "review", "submit", "--id", rid, "--value", "80", "--reviewer", "bob", "--reason", "改判",
            "--supersede",
        )
        self.assertEqual(rc, 0, env)
        d = env["data"]
        self.assertFalse(env["meta"].get("idempotent"))
        self.assertEqual(d["review_status"], "corrected")
        self.assertEqual(d["final_value"], "80")
        self.assertEqual(d["human_corrected_value"], "80")
        self.assertEqual(d["decision_seq"], 2)
        self.assertTrue(d["is_supersede"])
        h4 = self.history(rid)
        self.assertEqual(h4["corrections_total"], 2)
        c1, c2 = h4["corrections"]
        self.assertEqual((c1["decision_seq"], c1["approval_status"], c1["corrected_value"]), (1, "superseded", "70.5"))
        self.assertEqual(c1["is_supersede"], 0)
        self.assertEqual((c2["decision_seq"], c2["approval_status"], c2["previous_value"], c2["corrected_value"]),
                         (2, "approved", "70.5", "80"))
        self.assertEqual(c2["is_supersede"], 1)
        self.assertEqual(c2["reviewer"], "bob")
        self.assertEqual(c2["correction_reason"], "改判")
        # Both correction rows keep the immutable raw OCR snapshot.
        self.assertEqual(c1["raw_ocr"], "7005")
        self.assertEqual(c2["raw_ocr"], "7005")
        event_types = [e["event_type"] for e in h4["events"]]
        self.assertEqual(event_types[:4], ["created", "corrected", "superseded", "corrected"])

        # Supersede with confirm -> final history pending->corrected->superseded->confirmed.
        rc, env, _ = self.cli(
            "review", "confirm", "--id", rid, "--reviewer", "carol", "--reason", "最终确认", "--supersede"
        )
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "confirmed")
        self.assertEqual(env["data"]["final_value"], "80")
        self.assertEqual(env["data"]["human_corrected_value"], "80")
        self.assertEqual(env["data"]["decision_seq"], 3)
        self.assertEqual(env["data"]["correction_type"], "none")

        h5 = self.history(rid)
        self.assertEqual(h5["corrections_total"], 3)
        self.assertEqual([c["approval_status"] for c in h5["corrections"]],
                         ["superseded", "superseded", "approved"])
        self.assertEqual([c["action"] for c in h5["corrections"]],
                         ["manual_input", "manual_input", "confirm"])
        self.assertEqual([c["decision_seq"] for c in h5["corrections"]], [1, 2, 3])
        self.assertEqual([c["is_supersede"] for c in h5["corrections"]], [0, 1, 1])
        self.assertEqual(h5["corrections"][2]["corrected_value"], "80")
        self.assertEqual(h5["record"]["raw_ocr"], "7005")
        self.assertEqual(h5["record"]["final_value"], "80")
        self.assertEqual(h5["record"]["review_status"], "confirmed")
        self.assertEqual(h5["record"]["decision_seq"], 3)
        event_types = [e["event_type"] for e in h5["events"]]
        self.assertEqual(event_types, ["created", "corrected", "superseded", "corrected", "superseded", "confirmed"])

        # Terminal cancelled record: no correction row, further decisions rejected.
        rid5 = self.rid(batch, KEY_5)
        rc, env, _ = self.cli("review", "cancel", "--id", rid5, "--reason", "证据作废", "--reviewer", "admin")
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "cancelled")
        self.assertEqual(env["data"]["decision_seq"], 0)
        hc = self.history(rid5)
        self.assertEqual(hc["corrections_total"], 0)
        self.assertEqual([e["event_type"] for e in hc["events"]], ["created", "cancelled"])
        rc, env, _ = self.cli("review", "confirm", "--id", rid5, "--reviewer", "alice")
        self.assertEqual(rc, 4, env)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "INVALID_STATE_TRANSITION")

    def test_05_skip_stays_pending_and_leaves_pending_worklist(self):
        batch = self.setup_ingested()
        rid = self.rid(batch, KEY_487)

        rc, env, _ = self.cli("review", "skip", "--id", rid, "--reviewer", "tester-a", "--reason", "稍后再看")
        self.assertEqual(rc, 0, env)
        d = env["data"]
        self.assertEqual(d["review_status"], "pending")
        self.assertEqual(d["decision_seq"], 0)
        self.assertTrue(d.get("deferred"))

        # 暂存后：review_status 仍是 pending、不产生 correction，但已移出待核对工作区
        data, items = self.items_by_key(batch)
        self.assertEqual(data["total"], TOTAL_RECORDS - 1)
        self.assertNotIn(KEY_487, items)
        deferred_data, deferred_items = self.items_by_key(batch, status="deferred")
        self.assertEqual(deferred_data["total"], 1)
        self.assertIn(KEY_487, deferred_items)
        self.assertEqual(deferred_items[KEY_487]["review_status"], "pending")
        self.assertEqual(deferred_items[KEY_487]["final_value"], "487")

        hist = self.history(rid)
        self.assertEqual(hist["corrections_total"], 0)
        self.assertEqual([e["event_type"] for e in hist["events"]], ["created", "skipped"])
        self.assertEqual(hist["record"]["review_status"], "pending")

        rc, env, _ = self.cli("review", "summary", "--batch", batch)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["total"], TOTAL_RECORDS)
        self.assertEqual(env["data"]["pending"], TOTAL_RECORDS)
        self.assertEqual(env["data"]["deferred"], 1)
        self.assertEqual(env["data"]["pending_work"], TOTAL_RECORDS - 1)
        self.assertEqual(env["data"]["skipped_events"], 1)

        # Skipping twice appends another event but still no correction.
        rc, env, _ = self.cli("review", "skip", "--id", rid, "--reviewer", "tester-a")
        self.assertEqual(rc, 0, env)
        hist = self.history(rid)
        self.assertEqual(hist["corrections_total"], 0)
        self.assertEqual([e["event_type"] for e in hist["events"]], ["created", "skipped", "skipped"])
        rc, env, _ = self.cli("review", "summary", "--batch", batch)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["skipped_events"], 2)

        # release 把这一格退回待核对工作区
        rc, env, _ = self.cli("review", "release", "--id", rid, "--reviewer", "tester-a")
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "pending")
        data, items = self.items_by_key(batch)
        self.assertEqual(data["total"], TOTAL_RECORDS)
        self.assertIn(KEY_487, items)
        _, deferred_items = self.items_by_key(batch, status="deferred")
        self.assertNotIn(KEY_487, deferred_items)
        rc, env, _ = self.cli("review", "summary", "--batch", batch)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["deferred"], 0)
        self.assertEqual(env["data"]["pending_work"], TOTAL_RECORDS)

        # Once decided, skip is no longer allowed.
        rc, env, _ = self.cli("review", "confirm", "--id", rid, "--reviewer", "tester-a")
        self.assertEqual(rc, 0, env)
        rc, env, _ = self.cli("review", "skip", "--id", rid, "--reviewer", "tester-a")
        self.assertEqual(rc, 4, env)
        self.assertFalse(env["ok"])


class TestIngestIdempotencyAndConflicts(AcceptanceBase):
    def test_06_reingest_idempotent_and_payload_conflict(self):
        batch = self.setup_ingested()
        rid487 = self.rid(batch, KEY_487)
        rid7005 = self.rid(batch, KEY_7005)

        # Repeat ingest of identical evidence: idempotent, no new rows.
        rc, env = self.ingest()
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["meta"].get("idempotent"))
        self.assertTrue(env["data"]["idempotent"])
        self.assertFalse(env["data"]["batch_created"])
        self.assertEqual(env["data"]["batch_id"], batch)
        self.assertEqual(env["data"]["stats"]["records_created"], 0)
        self.assertEqual(env["data"]["stats"]["records_existing"], TOTAL_RECORDS)
        self.assertEqual(env["data"]["stats"]["pending"], TOTAL_RECORDS)
        con = self.raw_db()
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM review_records").fetchone()[0], TOTAL_RECORDS)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM batches").fetchone()[0], 1)
        finally:
            con.close()

        # Decisions survive a re-ingest.
        rc, env, _ = self.cli("review", "confirm", "--id", rid487, "--reviewer", "tester-a")
        self.assertEqual(rc, 0, env)
        rc, env = self.ingest()
        self.assertEqual(rc, 0, env)
        rc, env, _ = self.get(rid487)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "confirmed")

        # Same record identity with a different payload inside one evidence -> conflict, no overwrite.
        conflict = json.loads(json.dumps(self.evidence))
        dup = json.loads(json.dumps(next(r for r in conflict["records"]
                                         if (r["grid_row"], r["grid_col"], r["field_name"]) == KEY_7005)))
        dup["raw_ocr"] = "7005X"
        dup["original_value"] = "7005X"
        conflict["records"].append(dup)
        rc, env = self.ingest(name="experiments/ocr_feedback/evidence/acceptance_conflict.json",
                              evidence_obj=conflict)
        self.assertEqual(rc, 4, env)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "RECORD_PAYLOAD_CONFLICT")
        con = self.raw_db()
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM review_records").fetchone()[0], TOTAL_RECORDS)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM batches").fetchone()[0], 1)
            stored = con.execute(
                "SELECT raw_ocr, original_value, final_value FROM review_records WHERE record_id=?", (rid7005,)
            ).fetchone()
            self.assertEqual(stored, ("7005", "7005", "7005"))
        finally:
            con.close()
        rc, env, _ = self.get(rid7005)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["raw_ocr"], "7005")
        self.assertEqual(env["data"]["final_value"], "7005")

        # Changed evidence -> a new batch; the old batch and its decisions are not overwritten.
        changed = json.loads(json.dumps(self.evidence))
        for r in changed["records"]:
            if (r["grid_row"], r["grid_col"], r["field_name"]) == KEY_7005:
                r["confidence"] = 0.98
        rc, env = self.ingest(name="experiments/ocr_feedback/evidence/acceptance_ev2.json",
                              evidence_obj=changed)
        self.assertEqual(rc, 0, env)
        batch2 = env["data"]["batch_id"]
        self.assertNotEqual(batch2, batch)
        self.assertTrue(env["data"]["batch_created"])
        self.assertEqual(env["data"]["stats"]["records_created"], TOTAL_RECORDS)
        old_data, old_items = self.items_by_key(batch, status="all")
        self.assertEqual(old_data["total"], TOTAL_RECORDS)
        self.assertEqual(old_items[KEY_487]["review_status"], "confirmed")
        self.assertEqual(old_items[KEY_7005]["raw_ocr"], "7005")
        self.assertEqual(old_items[KEY_7005]["confidence"], 0.99)
        new_data, new_items = self.items_by_key(batch2, status="all")
        self.assertEqual(new_data["total"], TOTAL_RECORDS)
        for item in new_items.values():
            self.assertEqual(item["review_status"], "pending")
        self.assertEqual(new_items[KEY_7005]["confidence"], 0.98)
        self.assertNotEqual(old_items[KEY_7005]["record_id"], new_items[KEY_7005]["record_id"])


class TestImageFailuresAndProjectMigration(AcceptanceBase):
    def test_07_missing_and_changed_image(self):
        batch = self.setup_ingested()
        rid7005 = self.rid(batch, KEY_7005)
        rid487 = self.rid(batch, KEY_487)
        riddish = self.rid(batch, KEY_DTM)

        # --- missing image -------------------------------------------------
        self.img_path.unlink()
        rc, env, _ = self.get(rid7005)
        self.assertEqual(rc, 5, env)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "IMAGE_NOT_FOUND")
        self.assertEqual(env["error"]["details"]["record_id"], rid7005)
        self.assertEqual(env["error"]["details"]["path"], IMAGE_REL)

        # list does not fail; it marks image.exists=false and reports the image error.
        data, items = self.items_by_key(batch, status="all")
        self.assertEqual(data["total"], TOTAL_RECORDS)
        i = items[KEY_7005]
        self.assertFalse(i["image"]["exists"])
        self.assertEqual(i["review_status"], "pending")
        image_err = i.get("image_error") or {}
        self.assertEqual(image_err.get("code"), "IMAGE_NOT_FOUND")
        self.assertIn("IMAGE_NOT_FOUND", {w["code"] for w in data["warnings"]})

        # submit still works and carries a warning.
        rc, env, _ = self.cli(
            "review", "submit", "--id", rid7005, "--value", "70.5", "--reviewer", "tester-a"
        )
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "corrected")
        self.assertEqual(env["data"]["final_value"], "70.5")
        self.assertIn("IMAGE_NOT_FOUND", self.warning_codes(env))

        # history is still readable; get still reports the missing image.
        hist = self.history(rid7005)
        self.assertEqual(hist["corrections_total"], 1)
        self.assertEqual(hist["record"]["raw_ocr"], "7005")
        rc, env, _ = self.get(rid7005)
        self.assertEqual(rc, 5, env)
        self.assertEqual(env["error"]["code"], "IMAGE_NOT_FOUND")

        # confirm on another record also works with a warning while image is missing.
        rc, env, _ = self.cli("review", "confirm", "--id", rid487, "--reviewer", "tester-a")
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "confirmed")
        self.assertIn("IMAGE_NOT_FOUND", self.warning_codes(env))

        # --- changed image -------------------------------------------------
        self.img_path.write_bytes(b"DIFFERENT-IMAGE-CONTENT-AFTER-INGEST")
        rc, env, _ = self.get(rid487)
        self.assertEqual(rc, 5, env)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "IMAGE_CHANGED")
        # B1 (T2 review): plain list only checks existence; sha256/IMAGE_CHANGED need --verify-image.
        data = self.list_pending(batch, extra=("--status", "all"))
        items = {(i["grid_row"], i["grid_col"], i["field_name"]): i for i in data["items"]}
        self.assertTrue(items[KEY_487]["image"]["exists"])
        self.assertIsNone(items[KEY_487]["image"]["sha256"])
        self.assertIsNone(items[KEY_487]["image"]["sha256_ok"])
        self.assertIsNone(items[KEY_487].get("image_error"))
        self.assertNotIn("IMAGE_CHANGED", self.warning_codes({"data": data}))
        data = self.list_pending(batch, extra=("--status", "all", "--verify-image"))
        items = {(i["grid_row"], i["grid_col"], i["field_name"]): i for i in data["items"]}
        self.assertTrue(items[KEY_487]["image"]["exists"])
        self.assertFalse(items[KEY_487]["image"]["sha256_ok"])
        self.assertEqual((items[KEY_487].get("image_error") or {}).get("code"), "IMAGE_CHANGED")

        # submit still allowed with an IMAGE_CHANGED warning.
        rc, env, _ = self.cli(
            "review", "submit", "--id", riddish, "--value", "PEM", "--reviewer", "tester-a"
        )
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "corrected")
        self.assertEqual(env["data"]["final_value"], "PEM")
        self.assertIn("IMAGE_CHANGED", self.warning_codes(env))

    def test_08_project_root_copied_to_new_path_still_works(self):
        batch = self.setup_ingested()
        rid487 = self.rid(batch, KEY_487)
        rid7005 = self.rid(batch, KEY_7005)
        rc, env, _ = self.cli("review", "confirm", "--id", rid487, "--reviewer", "tester-a")
        self.assertEqual(rc, 0, env)

        # Copy the whole project root to a brand-new path, then remove the old path.
        new_root = self.tmp / "copied_project_new_location"
        shutil.copytree(self.root, new_root)
        old_gone = self.tmp / "old_project_renamed"
        self.root.rename(old_gone)

        # Explicit --root pointing at the copied root.
        rc, env, _ = self.cli("review", "get", "--id", rid487, root=new_root)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "confirmed")
        self.assertTrue(env["data"]["image"]["exists"])
        abs_img = Path(env["data"]["image"]["absolute_path"])
        self.assertTrue(abs_img.is_relative_to(new_root.resolve()), str(abs_img))
        self.assertTrue(abs_img.is_file())

        rc, env, _ = self.cli("review", "list", "--batch", batch, "--limit", "100", root=new_root)
        self.assertEqual(rc, 0, env)
        data = env["data"]
        self.assertEqual(data["total"], TOTAL_RECORDS - 1)  # one record already confirmed
        self.assertTrue(all(i["image"]["exists"] for i in data["items"]))

        rc, env, _ = self.cli(
            "review", "submit", "--id", rid7005, "--value", "70.5", "--reviewer", "tester-b", root=new_root
        )
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["final_value"], "70.5")

        # Root auto-detected from cwd (no --root): cwd is the copied root.
        rc, env, _ = self.cli("review", "get", "--id", rid7005, root="__omit__", cwd=new_root)
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["data"]["image"]["exists"])
        self.assertEqual(env["data"]["final_value"], "70.5")

        # Root from OCR_FEEDBACK_ROOT env (no --root), cwd elsewhere.
        rc, env, _ = self.cli(
            "review", "get", "--id", rid487, root="__omit__", cwd=self.tmp,
            env_extra={"OCR_FEEDBACK_ROOT": str(new_root)},
        )
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "confirmed")

        # A directory without the root marker is rejected with ROOT_NOT_FOUND (exit 5).
        empty = self.tmp / "not_a_project"
        empty.mkdir()
        rc, env, _ = self.cli("feedback", "init", root=empty)
        self.assertEqual(rc, 5, env)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "ROOT_NOT_FOUND")


class TestExportAndBackupRestore(AcceptanceBase):
    def test_09_export_jsonl_csv_deterministic_and_rows(self):
        batch = self.setup_ingested()
        rid487 = self.rid(batch, KEY_487)
        rid7005 = self.rid(batch, KEY_7005)
        rc, env, _ = self.cli("review", "confirm", "--id", rid487, "--reviewer", "tester-a")
        self.assertEqual(rc, 0, env)
        rc, env, _ = self.cli(
            "review", "submit", "--id", rid7005, "--value", "70.5",
            "--source", "candidate", "--candidate-ref", "suggested_candidates[0]", "--reviewer", "tester-a",
        )
        self.assertEqual(rc, 0, env)

        expected_keys = [(r, c, f) for (r, c, f) in EXPORT_ORDER]

        # JSONL via stdout.
        rc, env, _ = self.cli("feedback", "export", "--format", "jsonl")
        self.assertEqual(rc, 0, env)
        d = env["data"]
        self.assertEqual(d["format"], "jsonl")
        self.assertEqual(d["records"], TOTAL_RECORDS)
        lines = d["content"].splitlines()
        self.assertEqual(len(lines), TOTAL_RECORDS)
        rows = [json.loads(line) for line in lines]
        self.assertEqual([(r["grid_row"], r["grid_col"], r["field_name"]) for r in rows], expected_keys)
        self.assertTrue(all(r["batch_id"] == batch for r in rows))
        self.assertEqual(rows[0]["views_source"], "unavailable")
        self.assertIsNone(rows[0]["six_view_candidates"])

        content_jsonl = d["content"]
        rc, env, _ = self.cli("feedback", "export", "--format", "jsonl")
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["content"], content_jsonl, "JSONL export is not deterministic")

        # JSONL with corrections + events.
        rc, env, _ = self.cli(
            "feedback", "export", "--format", "jsonl", "--include", "corrections", "--include", "events"
        )
        self.assertEqual(rc, 0, env)
        rows_inc = [json.loads(line) for line in env["data"]["content"].splitlines()]
        self.assertEqual(len(rows_inc), TOTAL_RECORDS)
        by_id = {r["record_id"]: r for r in rows_inc}
        self.assertEqual(len(by_id[rid7005]["corrections"]), 1)
        self.assertEqual(by_id[rid7005]["corrections"][0]["corrected_value"], "70.5")
        self.assertEqual([c["decision_seq"] for c in by_id[rid487]["corrections"]], [1])
        self.assertIn("confirmed", [e["event_type"] for e in by_id[rid487]["events"]])
        self.assertIn("created", [e["event_type"] for e in by_id[rid7005]["events"]])

        # CSV via stdout.
        rc, env, _ = self.cli("feedback", "export", "--format", "csv")
        self.assertEqual(rc, 0, env)
        d = env["data"]
        self.assertEqual(d["format"], "csv")
        self.assertEqual(d["records"], TOTAL_RECORDS)
        csv_text = d["content"]
        csv_rows = list(csv.reader(io.StringIO(csv_text)))
        self.assertEqual(len(csv_rows), TOTAL_RECORDS + 1)
        header = csv_rows[0]
        self.assertEqual(header[0], "record_id")
        for col in ("raw_ocr", "original_value", "final_value", "human_corrected_value",
                    "review_status", "reviewer", "suggested_candidates"):
            self.assertIn(col, header)
        dict_rows = [dict(zip(header, r)) for r in csv_rows[1:]]
        self.assertEqual([(int(r["grid_row"]), int(r["grid_col"]), r["field_name"]) for r in dict_rows],
                         expected_keys)
        csv_by_id = {r["record_id"]: r for r in dict_rows}
        self.assertEqual(csv_by_id[rid7005]["final_value"], "70.5")
        self.assertEqual(csv_by_id[rid7005]["review_status"], "corrected")
        self.assertEqual(csv_by_id[rid487]["review_status"], "confirmed")
        self.assertEqual(csv_by_id[rid7005]["raw_ocr"], "7005")
        self.assertNotIn("\ufeff", csv_text[:1])

        rc, env, _ = self.cli("feedback", "export", "--format", "csv")
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["content"], csv_text, "CSV export is not deterministic")

        # CSV with BOM.
        rc, env, _ = self.cli("feedback", "export", "--format", "csv", "--bom")
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["data"]["content"].startswith("\ufeff"))
        self.assertEqual(env["data"]["content"].lstrip("\ufeff"), csv_text)

        # Export to --out file: same content, reported records/bytes match.
        rc, env, _ = self.cli("feedback", "export", "--format", "csv", "--out", "export/out.csv")
        self.assertEqual(rc, 0, env)
        out_path = self.root / "export" / "out.csv"
        self.assertTrue(out_path.is_file())
        self.assertEqual(out_path.read_text(encoding="utf-8"), csv_text)
        self.assertEqual(env["data"]["records"], TOTAL_RECORDS)
        self.assertEqual(env["data"]["bytes"], len(csv_text.encode("utf-8")))

        # Batch filter and BATCH_NOT_FOUND.
        rc, env, _ = self.cli("feedback", "export", "--format", "jsonl", "--batch", batch)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["records"], TOTAL_RECORDS)
        rc, env, _ = self.cli("feedback", "export", "--format", "jsonl", "--batch", "b_doesnotexist0000")
        self.assertEqual(rc, 3, env)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "BATCH_NOT_FOUND")

    def test_10_backup_restore_round_trip(self):
        batch = self.setup_ingested()
        rid487 = self.rid(batch, KEY_487)
        rid7005 = self.rid(batch, KEY_7005)
        rc, env, _ = self.cli("review", "confirm", "--id", rid487, "--reviewer", "tester-a")
        self.assertEqual(rc, 0, env)
        rc, env, _ = self.cli("feedback", "export", "--format", "jsonl")
        self.assertEqual(rc, 0, env)
        snapshot = env["data"]["content"]

        # Backup.
        rc, env, _ = self.cli("feedback", "backup", "--to", "backup/feedback_backup.db")
        self.assertEqual(rc, 0, env)
        d = env["data"]
        self.assertEqual(d["integrity_check"], "ok")
        self.assertTrue(d["backup_ok"])
        backup_path = self.root / "backup" / "feedback_backup.db"
        self.assertTrue(backup_path.is_file())
        self.assertGreater(backup_path.stat().st_size, 0)

        # Mutate after backup: submit 7005 and skip 5.
        rc, env, _ = self.cli(
            "review", "submit", "--id", rid7005, "--value", "70.5", "--reviewer", "tester-b"
        )
        self.assertEqual(rc, 0, env)
        rc, env, _ = self.cli("review", "skip", "--id", self.rid(batch, KEY_5), "--reviewer", "tester-b")
        self.assertEqual(rc, 0, env)
        rc, env, _ = self.cli("feedback", "export", "--format", "jsonl")
        self.assertEqual(rc, 0, env)
        self.assertNotEqual(env["data"]["content"], snapshot)

        # Restore: brings back the exact backup state.
        rc, env, _ = self.cli("feedback", "restore", "--from", "backup/feedback_backup.db")
        self.assertEqual(rc, 0, env)
        d = env["data"]
        self.assertEqual(d["integrity_check"], "ok")
        self.assertEqual(d["records"], TOTAL_RECORDS)
        self.assertEqual(d["batches"], 1)
        self.assertTrue(d.get("previous_backup"))

        rc, env, _ = self.cli("feedback", "export", "--format", "jsonl")
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["content"], snapshot, "data after restore differs from backup snapshot")

        rc, env, _ = self.get(rid7005)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "pending")
        self.assertEqual(env["data"]["final_value"], "7005")
        self.assertEqual(env["data"]["decision_seq"], 0)
        rc, env, _ = self.get(rid487)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["review_status"], "confirmed")
        self.assertEqual(env["data"]["final_value"], "487")

        # Restoring twice from the same backup stays stable.
        rc, env, _ = self.cli("feedback", "restore", "--from", "backup/feedback_backup.db")
        self.assertEqual(rc, 0, env)
        rc, env, _ = self.cli("feedback", "export", "--format", "jsonl")
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["content"], snapshot)

        # Unsafe / invalid backup and restore paths.
        rc, env, _ = self.cli("feedback", "backup", "--to", "../escape.db")
        self.assertEqual(rc, 5, env)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "PATH_OUTSIDE_ROOT")

        rc, env, _ = self.cli("feedback", "restore", "--from", "backup/does_not_exist.db")
        self.assertEqual(rc, 5, env)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "IO_ERROR")

        garbage = self.root / "backup" / "garbage.db"
        garbage.write_text("this is not a sqlite database", encoding="utf-8")
        rc, env, _ = self.cli("feedback", "restore", "--from", "backup/garbage.db")
        self.assertEqual(rc, 1, env)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "DB_ERROR")
        # The live DB is untouched after the rejected restore.
        rc, env, _ = self.cli("feedback", "export", "--format", "jsonl")
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["content"], snapshot)


class TestErrorEnvelopesAndUsage(AcceptanceBase):
    def test_11_error_envelopes_and_exit_codes(self):
        batch = self.setup_ingested()
        rid487 = self.rid(batch, KEY_487)
        rid7005 = self.rid(batch, KEY_7005)
        rc, env, _ = self.cli("review", "confirm", "--id", rid487, "--reviewer", "tester-a")
        self.assertEqual(rc, 0, env)

        def assert_error(rc, env, expected_rc, expected_code=None, allowed_codes=None):
            self.assertEqual(rc, expected_rc, env)
            self.assertFalse(env["ok"], env)
            code = env["error"]["code"]
            if expected_code is not None:
                self.assertEqual(code, expected_code)
            if allowed_codes is not None:
                self.assertIn(code, allowed_codes)

        # Unknown subcommand / unknown option / missing required option -> USAGE, exit 2.
        rc, env, _ = self.cli("review", "bogus-command")
        assert_error(rc, env, 2, "USAGE")
        rc, env, _ = self.cli("review", "list", "--batch", batch, "--no-such-option")
        assert_error(rc, env, 2, "USAGE")
        rc, env, _ = self.cli("review", "submit", "--id", rid7005)
        assert_error(rc, env, 2, "USAGE")
        rc, env, _ = self.cli("review", "get")
        assert_error(rc, env, 2, "USAGE")

        # Empty / whitespace-only reviewer -> VALIDATION_ERROR, exit 4.
        rc, env, _ = self.cli("review", "confirm", "--id", rid7005, "--reviewer", "   ")
        assert_error(rc, env, 4, "VALIDATION_ERROR")
        # Nothing was decided by the rejected call.
        rc, env, _ = self.get(rid7005)
        self.assertEqual(env["data"]["review_status"], "pending")

        # Default reviewer and env reviewer.
        rc, env, _ = self.cli("review", "confirm", "--id", rid7005)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["reviewer"], "workbuddy:user")
        riddish = self.rid(batch, KEY_DTM)
        rc, env, _ = self.cli(
            "review", "confirm", "--id", riddish,
            env_extra={"OCR_FEEDBACK_REVIEWER": "env-user"},
        )
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["reviewer"], "env-user")

        # Illegal paths -> PATH_OUTSIDE_ROOT, exit 5.
        rc, env, _ = self.cli("feedback", "ingest", "--evidence", "../outside.json")
        assert_error(rc, env, 5, "PATH_OUTSIDE_ROOT")
        rc, env, _ = self.cli("feedback", "ingest", "--evidence", str((self.root / EVIDENCE_REL).resolve()))
        assert_error(rc, env, 5, "PATH_OUTSIDE_ROOT")
        evil = json.loads(json.dumps(self.evidence))
        evil["images"][0]["rel_path"] = "../escape.jpg"
        for rec in evil["records"]:
            rec["image_rel_path"] = "../escape.jpg"
        rc, env = self.ingest(name="experiments/ocr_feedback/evidence/acceptance_escape.json", evidence_obj=evil)
        assert_error(rc, env, 5, "PATH_OUTSIDE_ROOT")

        # Invalid evidence schema -> VALIDATION_ERROR, exit 4.
        bad_schema = json.loads(json.dumps(self.evidence))
        bad_schema["schema"] = "ocr_evidence/v2"
        rc, env = self.ingest(name="experiments/ocr_feedback/evidence/acceptance_badschema.json",
                              evidence_obj=bad_schema)
        assert_error(rc, env, 4, "VALIDATION_ERROR")

        # Missing objects -> exit 3.
        rc, env, _ = self.get("rr_0000000000000000")
        assert_error(rc, env, 3, "RECORD_NOT_FOUND")
        rc, env, _ = self.cli("review", "list", "--batch", "b_missing0000000000")
        assert_error(rc, env, 3, "BATCH_NOT_FOUND")
        rc, env, _ = self.cli("review", "history", "--id", "rr_0000000000000000")
        assert_error(rc, env, 3, "RECORD_NOT_FOUND")

        # Rejected decisions do not write rows (record count still TOTAL_RECORDS).
        data, _ = self.items_by_key(batch, status="all")
        self.assertEqual(data["total"], TOTAL_RECORDS)
        con = self.raw_db()
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM review_records").fetchone()[0], TOTAL_RECORDS)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM batches").fetchone()[0], 1)
        finally:
            con.close()

        # --pretty still prints exactly one JSON object on stdout.
        rc, env, proc = self.cli("review", "list", "--batch", batch, "--pretty")
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["ok"])
        self.assertIn("\n", proc.stdout)
        self.assertTrue(proc.stdout.strip().startswith("{"))
        self.assertTrue(proc.stdout.strip().endswith("}"))

        # A command that returns a successful envelope also has meta.api and single JSON.
        rc, env, _ = self.cli("review", "summary", "--batch", batch)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["data"]["total"], TOTAL_RECORDS)
        self.assertEqual(env["data"]["skipped_events"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
