"""Tests for feedback_engine.webui (local review UI + corpus materialization).

Stdlib only; no network, no real OCR. Grid/crop is faked.
Run from experiments/ocr_feedback:
    python -B -m unittest discover -s tests -v
"""

from __future__ import annotations

import copy
import csv
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import uuid
import urllib.request
from http.client import HTTPConnection
from pathlib import Path

FEEDBACK_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = FEEDBACK_DIR.parents[1]
if str(FEEDBACK_DIR) not in sys.path:
    sys.path.insert(0, str(FEEDBACK_DIR))

from feedback_engine import review as review_mod  # noqa: E402
from feedback_engine.corpus import CorpusRecorder, MANIFEST_FIELDS, date_from_image_path  # noqa: E402
from feedback_engine.db import initialize, open_db  # noqa: E402
from feedback_engine.ingest import ingest_evidence  # noqa: E402
from feedback_engine.webui import server as webui_server  # noqa: E402

FIXTURE = FEEDBACK_DIR / "evidence" / "fixtures" / "ocr_evidence_1127.json"


class _FakeCv2:
    IMWRITE_JPEG_QUALITY = 1
    INTER_CUBIC = 2

    @staticmethod
    def imencode(ext, img, params=None):
        # Deterministic tiny payload that still looks like a JPEG header.
        shape = getattr(img, "shape", None)
        if shape and len(shape) >= 2:
            h, w = int(shape[0]), int(shape[1])
        else:
            h = len(img)
            w = len(img[0]) if h else 0
        payload = b"\xff\xd8FAKEJPEG" + f"{w}x{h}".encode() + b"\xff\xd9"

        class _Buf:
            def tobytes(self_inner):
                return payload

        return True, _Buf()

    @staticmethod
    def resize(img, dsize=None, fx=1, fy=1, interpolation=None):
        h = max(1, int(round(len(img) * float(fy))))
        w = max(1, int(round(len(img[0]) * float(fx))))
        return _FakeImg(h, w, 3)


class _FakeImg:
    """Minimal numpy-like 2D image supporting img[y0:y1, x0:x1] slicing."""

    def __init__(self, h, w, c=3):
        self.h = h
        self.w = w
        self.c = c
        self.size = h * w * c

    @property
    def shape(self):
        return (self.h, self.w, self.c)

    def __getitem__(self, key):
        if isinstance(key, tuple):
            ys, xs = key[0], key[1]
            y0 = 0 if ys.start is None else ys.start
            y1 = self.h if ys.stop is None else ys.stop
            x0 = 0 if xs.start is None else xs.start
            x1 = self.w if xs.stop is None else xs.stop
            y0 = max(0, min(self.h, int(y0)))
            y1 = max(0, min(self.h, int(y1)))
            x0 = max(0, min(self.w, int(x0)))
            x1 = max(0, min(self.w, int(x1)))
            return _FakeImg(max(0, y1 - y0), max(0, x1 - x0), self.c)
        if isinstance(key, int):
            # Return a fake row so len(img[0]) works.
            return _FakeImg(1, self.w, self.c)
        raise TypeError(key)

    def __len__(self):
        return self.h


class _FakeGrids:
    """Fake grid locator/cropper for tests (no cv2 / no recognize.py)."""

    def __init__(self, root, *, fail_reason=None):
        self.root = Path(root)
        self.fail_reason = fail_reason
        self.calls = []

    def locate(self, rel_path, kind, grid_row, grid_col):
        self.calls.append(("locate", rel_path, kind, int(grid_row), int(grid_col)))
        if self.fail_reason:
            return None, None, self.fail_reason
        x0 = 100 + int(grid_col) * 50
        y0 = 200 + int(grid_row) * 30
        return _FakeImg(2600, 3600), [x0, y0, x0 + 40, y0 + 20], None

    def crop(self, rel_path, kind, grid_row, grid_col):
        self.calls.append(("crop", rel_path, kind, int(grid_row), int(grid_col)))
        if self.fail_reason:
            return None, None, self.fail_reason
        x0 = 100 + int(grid_col) * 50
        y0 = 200 + int(grid_row) * 30
        return b"\xff\xd8\xff\xd9", [x0, y0, x0 + 40, y0 + 20], None

    def _image(self, rel_path):
        return _FakeImg(2600, 3600)

    def mod(self):
        return type("M", (), {"cv2": _FakeCv2()})()


def _make_root(tmp: Path) -> Path:
    root = tmp / "root"
    (root / "production" / "加硬表识别" / "scripts").mkdir(parents=True)
    (root / "production" / "加硬表识别" / "scripts" / "recognize.py").write_text("# marker\n", encoding="utf-8")
    return root


def _make_evidence(root: Path) -> dict:
    ev = copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8")))
    ev["source_dir"] = "runs/src"
    ev["output_dir"] = "runs/out"
    img_rel = "runs/src/生产记录表1127夜班.jpg"
    img_abs = root / img_rel
    img_abs.parent.mkdir(parents=True, exist_ok=True)
    img_abs.write_bytes(b"fake-jpg-content-1127")
    ev["images"] = [
        {
            "rel_path": img_rel,
            "sha256": __import__("hashlib").sha256(b"fake-jpg-content-1127").hexdigest(),
            "width": 3566,
            "height": 2478,
            "kind": "hard",
        }
    ]
    for r in ev["records"]:
        r["image_rel_path"] = img_rel
        # 与 _FakeGrids.locate 一致；反映生产路径「提取期真实 bbox 为唯一权威坐标」
        x0 = 100 + int(r["grid_col"]) * 50
        y0 = 200 + int(r["grid_row"]) * 30
        r["bbox"] = [x0, y0, x0 + 40, y0 + 20]
    ev["records"][0]["business_rule_flags"] = [{"code": "NUM_UNPARSEABLE", "message": "bad", "detail": {}}]
    ev["records"][0]["confidence"] = 0.2
    ev["records"][0]["suggested_candidates"] = [{"value": "FIXED", "reason": "vlm", "source": "vlm:glm-4.1v-thinking-flash"}]
    ev["records"][1]["business_rule_flags"] = [{"code": "OCR_LOW_CONFIDENCE", "message": "low", "detail": {}}]
    ev["records"][1]["confidence"] = 0.4
    ev["records"][2]["business_rule_flags"] = []
    ev["records"][2]["confidence"] = 0.99
    return ev


class WebuiBase(unittest.TestCase):
    def setUp(self):
        base = Path(os.environ.get("FEEDBACK_TMP") or (Path(tempfile.gettempdir()) / "ocr_feedback_tests"))
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = base / f"webui_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        self.tmp.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = _make_root(self.tmp)
        self.store = self.root / "experiments" / "ocr_feedback" / "store"
        self.con = open_db(self.store)
        self.addCleanup(self.con.close)
        initialize(self.con)
        self.ev = _make_evidence(self.root)
        res = ingest_evidence(self.con, self.root, self.ev, source_label="test")
        self.batch_id = res["batch_id"]
        self.records = list(
            self.con.execute(
                "SELECT record_id, field_name, final_value, grid_row, grid_col, image_path, review_status "
                "FROM review_records WHERE batch_id=? ORDER BY image_path, grid_row, grid_col, field_name",
                (self.batch_id,),
            ).fetchall()
        )
        self.assertGreaterEqual(len(self.records), 3)

    def _start_server(self, *, fail_crop_reason=None):
        geom = webui_server.GeometryProvider(self.root, grids=_FakeGrids(self.root, fail_reason=fail_crop_reason))
        corpus = CorpusRecorder(self.root, grids=_FakeGrids(self.root, fail_reason=fail_crop_reason))
        srv = webui_server.create_server(self.root, self.store, port=0, geometry=geom, corpus=corpus)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        host, port = srv.server_address[:2]
        return srv, host, port

    def _request(self, port, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", port, timeout=10)
        payload = None
        hdrs = {"Accept": "application/json"}
        if headers:
            hdrs.update(headers)
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json; charset=utf-8"
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        text = raw.decode("utf-8", errors="replace")
        ctype = resp.getheader("Content-Type") or ""
        obj = json.loads(text) if "application/json" in ctype else None
        return resp.status, ctype, text, obj


class TestWebuiApi(WebuiBase):
    def test_index_and_batches(self):
        _srv, _host, port = self._start_server()
        status, ctype, text, _obj = self._request(port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("OCR-HC", text)
        self.assertIn("标注台", text)

        status, _ctype, _text, obj = self._request(port, "GET", "/api/batches")
        self.assertEqual(status, 200)
        self.assertTrue(obj["ok"])
        batches = obj["data"]["batches"]
        self.assertEqual(len(batches), 1)
        b = batches[0]
        self.assertEqual(b["batch_id"], self.batch_id)
        self.assertEqual(b["pending"], len(self.records))
        self.assertEqual(b["source_table"], "生产记录表1127夜班.jpg")
        self.assertGreaterEqual(b["candidate_count"], 1)

    def test_metrics_accuracy_api(self):
        _srv, _host, port = self._start_server()
        status, _ctype, _text, obj = self._request(port, "GET", "/api/metrics/accuracy")
        self.assertEqual(status, 200)
        self.assertTrue(obj["ok"])
        data = obj["data"]
        self.assertEqual(data["scope"]["decided_records"], 0)
        self.assertIsNone(data["overall"]["prefill"]["accuracy"])
        self.assertIn("memory", data)
        self.assertIn("vlm", data)
        status, _ctype, _text, obj2 = self._request(
            port, "GET", f"/api/metrics/accuracy?batch_id={self.batch_id}"
        )
        self.assertEqual(status, 200)
        self.assertEqual(obj2["data"]["scope"]["batch_id"], self.batch_id)
        status, _ctype, _text, _obj3 = self._request(
            port, "GET", "/api/metrics/accuracy?batch_id=b_not_exist"
        )
        self.assertEqual(status, 404)

    def test_priority_order_and_bbox(self):
        _srv, _host, port = self._start_server()
        status, _ctype, _text, obj = self._request(
            port, "GET", f"/api/batch/{self.batch_id}/records?status=pending&order=priority"
        )
        self.assertEqual(status, 200)
        items = obj["data"]["items"]
        self.assertEqual(len(items), len(self.records))
        self.assertEqual(items[0]["record_id"], self.records[0]["record_id"])
        self.assertEqual(items[0]["bbox"][0], 100 + int(items[0]["grid_col"]) * 50)
        self.assertTrue(items[0]["image_url"].startswith(f"/api/batch/{self.batch_id}/image?path="))

        status, _ctype, _text, obj2 = self._request(
            port, "GET", f"/api/batch/{self.batch_id}/records?status=pending&order=table"
        )
        self.assertEqual(status, 200)
        ids = [it["record_id"] for it in obj2["data"]["items"]]
        self.assertEqual(ids, [r["record_id"] for r in self.records])

    def test_decision_flow_writes_corpus_and_manifest(self):
        _srv, _host, port = self._start_server()
        r_confirm = self.records[2]["record_id"]
        r_submit = self.records[0]["record_id"]
        r_keep = self.records[1]["record_id"]
        r_skip = self.records[3]["record_id"] if len(self.records) > 3 else self.records[1]["record_id"]

        s, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {"record_id": r_confirm, "action": "confirm"})
        self.assertEqual(s, 200)
        self.assertTrue(obj["ok"])
        self.assertEqual(obj["data"]["decision"]["review_status"], "confirmed")
        self.assertTrue(obj["data"]["corpus"]["recorded"])
        self.assertTrue((self.root / "runs" / "corpus" / self.batch_id / f"{r_confirm}.jpg").is_file())
        # 2026-12-28 规则：@2x 放大图不再对每次决策生成（只在边框线 1/L 重检时内存裁中心图）
        self.assertFalse((self.root / "runs" / "corpus" / self.batch_id / f"{r_confirm}@2x.jpg").is_file())

        s, _ct, _tx, obj = self._request(
            port, "POST", "/api/decide", {"record_id": r_submit, "action": "submit", "value": "CORRECTED", "source": "manual"}
        )
        self.assertEqual(s, 200)
        d = obj["data"]["decision"]
        self.assertEqual(d["review_status"], "corrected")
        self.assertEqual(d["final_value"], "CORRECTED")
        self.assertTrue(obj["data"]["corpus"]["recorded"])

        s, _ct, _tx, obj = self._request(
            port, "POST", "/api/decide", {"record_id": r_keep, "action": "keep-original"}
        )
        self.assertEqual(s, 200)
        self.assertEqual(obj["data"]["decision"]["review_status"], "keep_original")

        s, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {"record_id": r_skip, "action": "skip"})
        self.assertEqual(s, 200)
        self.assertEqual(obj["data"]["decision"]["review_status"], "pending")
        self.assertIsNone(obj["data"]["corpus"])

        con = open_db(self.store)
        try:
            row = con.execute("SELECT review_status, final_value FROM review_records WHERE record_id=?", (r_confirm,)).fetchone()
            self.assertEqual(row["review_status"], "confirmed")
            row = con.execute("SELECT review_status, final_value FROM review_records WHERE record_id=?", (r_submit,)).fetchone()
            self.assertEqual(row["review_status"], "corrected")
            self.assertEqual(row["final_value"], "CORRECTED")
            row = con.execute("SELECT review_status, final_value, original_value FROM review_records WHERE record_id=?", (r_keep,)).fetchone()
            self.assertEqual(row["review_status"], "keep_original")
            self.assertEqual(row["final_value"], row["original_value"])
            row = con.execute("SELECT review_status FROM review_records WHERE record_id=?", (r_skip,)).fetchone()
            self.assertEqual(row["review_status"], "pending")
        finally:
            con.close()

        manifest = self.root / "runs" / "corpus" / "manifest.csv"
        self.assertTrue(manifest.is_file())
        with manifest.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual([r["record_id"] for r in rows].count(r_confirm), 1)
        self.assertEqual([r["record_id"] for r in rows].count(r_submit), 1)
        self.assertEqual([r["record_id"] for r in rows].count(r_keep), 1)
        self.assertEqual([r["record_id"] for r in rows].count(r_skip), 0)
        self.assertEqual(len(rows), 3)
        by_id = {r["record_id"]: r for r in rows}
        self.assertEqual(by_id[r_submit]["truth"], "CORRECTED")
        self.assertEqual(by_id[r_submit]["decision_source"], "manual")
        self.assertEqual(by_id[r_keep]["decision_source"], "manual")
        self.assertEqual(by_id[r_submit]["date"], "11.27")
        self.assertTrue(by_id[r_submit]["crop_path"].endswith(f"{r_submit}.jpg"))

    def test_manifest_idempotent_on_supersede(self):
        _srv, _host, port = self._start_server()
        rid = self.records[0]["record_id"]
        s, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {"record_id": rid, "action": "submit", "value": "A"})
        self.assertEqual(s, 200)
        s, _ct, _tx, obj = self._request(
            port, "POST", "/api/decide", {"record_id": rid, "action": "submit", "value": "B", "supersede": True}
        )
        self.assertEqual(s, 200)
        self.assertEqual(obj["data"]["decision"]["review_status"], "corrected")
        self.assertEqual(obj["data"]["decision"]["final_value"], "B")

        manifest = self.root / "runs" / "corpus" / "manifest.csv"
        with manifest.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        matches = [r for r in rows if r["record_id"] == rid]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["truth"], "B")

    def test_golden_banner_when_batch_complete(self):
        _srv, _host, port = self._start_server()
        for rec in self.records:
            s, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {"record_id": rec["record_id"], "action": "confirm"})
            self.assertEqual(s, 200, obj)
        s, _ct, _tx, obj = self._request(port, "GET", f"/api/batch/{self.batch_id}/summary")
        self.assertEqual(s, 200)
        data = obj["data"]
        self.assertEqual(data["pending"], 0)
        self.assertTrue(data["golden_export_ready"])
        self.assertFalse(data["golden_export_enabled"])
        status, ctype, body, _obj = self._request(port, "GET", f"/api/batch/{self.batch_id}/export.csv")
        self.assertEqual(status, 200)
        self.assertIn("text/csv", ctype)
        self.assertTrue(body.startswith("\ufeff图片,行,列"))
        self.assertIn("生产记录表1127夜班.jpg", body)

    def test_image_route_blocks_path_outside_batch(self):
        _srv, _host, port = self._start_server()
        img_path = self.ev["images"][0]["rel_path"]
        s, ctype, body, _obj = self._request(
            port, "GET", f"/api/batch/{self.batch_id}/image?path={__import__('urllib.parse').parse.quote(img_path, safe='')}"
        )
        self.assertEqual(s, 200)
        self.assertTrue(ctype.startswith("image/"))
        self.assertGreater(len(body), 0)

        s, _ct, _tx, obj = self._request(port, "GET", f"/api/batch/{self.batch_id}/image?path=../secret.jpg")
        self.assertEqual(s, 409)
        self.assertFalse(obj["ok"])
        self.assertEqual(obj["error"]["code"], "PATH_OUTSIDE_ROOT")

        s, _ct, _tx, obj = self._request(port, "GET", f"/api/batch/{self.batch_id}/image?path=runs/src/other.jpg")
        self.assertEqual(s, 409)
        self.assertFalse(obj["ok"])
        self.assertEqual(obj["error"]["code"], "VALIDATION_ERROR")

    def test_corpus_warning_non_blocking_when_bbox_missing(self):
        _srv, _host, port = self._start_server()
        rid = self.records[0]["record_id"]
        # 模拟旧记录缺 bbox：必须显式跳过素材存盘，禁止按 grid_row 推算
        self.con.execute("UPDATE review_records SET bbox = NULL WHERE record_id = ?", (rid,))
        self.con.commit()
        s, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {"record_id": rid, "action": "confirm"})
        self.assertEqual(s, 200)
        self.assertTrue(obj["ok"])
        self.assertEqual(obj["data"]["decision"]["review_status"], "confirmed")
        self.assertFalse(obj["data"]["corpus"]["recorded"])
        codes = [w.get("code") for w in obj["data"]["corpus"]["warnings"]]
        self.assertIn("CORPUS_BBOX_UNAVAILABLE", codes)
        self.assertIn("BBOX_MISSING_OR_INVALID", obj["data"]["corpus"]["warnings"][0]["message"])
        manifest = self.root / "runs" / "corpus" / "manifest.csv"
        self.assertFalse(manifest.exists())

    def test_undo_reports_not_supported_for_pending_origin(self):
        _srv, _host, port = self._start_server()
        rid = self.records[0]["record_id"]
        s, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {"record_id": rid, "action": "confirm"})
        self.assertEqual(s, 200)
        s, _ct, _tx, obj = self._request(port, "POST", "/api/undo", {"record_id": rid})
        self.assertEqual(s, 200)
        self.assertTrue(obj["ok"])
        self.assertFalse(obj["data"]["undone"])
        self.assertFalse(obj["data"]["supported"])
        con = open_db(self.store)
        try:
            row = con.execute("SELECT review_status FROM review_records WHERE record_id=?", (rid,)).fetchone()
            self.assertEqual(row["review_status"], "confirmed")
        finally:
            con.close()


class TestCorpusHelpers(unittest.TestCase):
    def test_date_from_image_path(self):
        self.assertEqual(date_from_image_path("runs/test/生产记录表1127夜班.jpg"), "11.27")
        self.assertEqual(date_from_image_path("runs/test_single/加硬镀膜镜片检验日报表/加硬镀膜镜片检验日报表1102A组1机-1.jpg"), "11.02")
        self.assertEqual(date_from_image_path("no_date.jpg"), "")

    def test_manifest_columns(self):
        self.assertEqual(
            MANIFEST_FIELDS,
            ("record_id", "batch", "field", "truth", "recorder", "date", "crop_path", "decision_source"),
        )


class TestRootResolution(unittest.TestCase):
    def test_resolve_root_lenient_accepts_inner_dir(self):
        base = Path(os.environ.get("FEEDBACK_TMP") or (Path(tempfile.gettempdir()) / "ocr_feedback_tests"))
        base.mkdir(parents=True, exist_ok=True)
        tmp = base / f"root_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        tmp.mkdir()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = _make_root(tmp)
        inner = root / "experiments" / "ocr_feedback"
        inner.mkdir(parents=True, exist_ok=True)
        resolved = webui_server._resolve_root_lenient(str(inner))
        self.assertEqual(resolved, root.resolve())
        resolved2 = webui_server._resolve_root_lenient(str(root / "experiments"))
        self.assertEqual(resolved2, root.resolve())

    def test_create_server_rejects_non_local_host(self):
        base = Path(os.environ.get("FEEDBACK_TMP") or (Path(tempfile.gettempdir()) / "ocr_feedback_tests"))
        base.mkdir(parents=True, exist_ok=True)
        tmp = base / f"root_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        tmp.mkdir()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = _make_root(tmp)
        store = root / "store"
        with self.assertRaises(ValueError):
            webui_server.create_server(root, store, host="0.0.0.0", port=0)


if __name__ == "__main__":
    unittest.main()


class TestStatsRowGuard(unittest.TestCase):
    def test_real_row_with_core_number_not_hidden(self):
        from feedback_engine.webui import server
        items = [
            {"image_path": "a.jpg", "grid_row": 4, "field_name": "炉号", "raw_ocr": "1", "final_value": "1"},
            {"image_path": "a.jpg", "grid_row": 4, "field_name": "检验数量", "raw_ocr": "110", "final_value": "110"},
            {"image_path": "a.jpg", "grid_row": 4, "field_name": "A", "raw_ocr": "109", "final_value": "109"},
        ]
        server._mark_stats_rows(items)
        self.assertFalse(any(it.get("stats_row") for it in items))

    def test_empty_stats_row_still_hidden(self):
        from feedback_engine.webui import server
        items = [
            {"image_path": "a.jpg", "grid_row": 9, "field_name": "镀膜工号", "raw_ocr": "_", "final_value": "_"},
            {"image_path": "a.jpg", "grid_row": 9, "field_name": "炉号", "raw_ocr": "-", "final_value": "-"},
            {"image_path": "a.jpg", "grid_row": 9, "field_name": "检验数量", "raw_ocr": "合计", "final_value": "合计"},
        ]
        server._mark_stats_rows(items)
        self.assertTrue(all(it.get("stats_row") for it in items))

    def test_decided_key_cells_not_treated_as_empty_stats(self):
        """复刻 2026-12-31 事故：已核对/已标 NA 的关键格不在 pending 列表里，不得误判整行为统计行。"""
        from feedback_engine.webui import server
        pending = [
            {"image_path": "a.jpg", "grid_row": 4, "field_name": "订单编号", "raw_ocr": "SEE-19760", "final_value": "SEE-19760"},
            {"image_path": "a.jpg", "grid_row": 4, "field_name": "镜片种类", "raw_ocr": "60球8", "final_value": "60球8"},
            {"image_path": "a.jpg", "grid_row": 4, "field_name": "加工要求", "raw_ocr": "20+1", "final_value": "20+1"},
        ]
        all_rows = pending + [
            {"image_path": "a.jpg", "grid_row": 4, "field_name": "镀膜工号", "raw_ocr": "2B", "final_value": "2B"},
            {"image_path": "a.jpg", "grid_row": 4, "field_name": "炉号", "raw_ocr": "NA", "final_value": "NA"},
        ]
        server._mark_stats_rows(pending, all_rows=all_rows)
        self.assertFalse(any(it.get("stats_row") for it in pending))

    def test_missing_key_column_not_stats(self):
        """关键列缺失（未印/未提取）依据不足，不判统计行；完成检验工号也不参与本表判定。"""
        from feedback_engine.webui import server
        items = [
            {"image_path": "a.jpg", "grid_row": 9, "field_name": "炉号", "raw_ocr": "-", "final_value": "-"},
            {"image_path": "a.jpg", "grid_row": 9, "field_name": "订单编号", "raw_ocr": "SEE-19760", "final_value": "SEE-19760"},
        ]
        server._mark_stats_rows(items)
        self.assertFalse(any(it.get("stats_row") for it in items))


class TestRowOps(WebuiBase):
    def test_reject_row(self):
        _, host, port = self._start_server()
        r6 = next(r for r in self.records if r["grid_row"] == 6)
        st, _, _, obj = self._request(port, "POST", "/api/record/reject-row",
                                      {"record_id": r6["record_id"]})
        self.assertEqual(st, 200)
        self.assertEqual(obj["data"]["rejected"], 3)
        got = self.con.execute(
            "SELECT review_status FROM review_records WHERE batch_id=? AND grid_row=6",
            (self.batch_id,),
        ).fetchall()
        self.assertTrue(all(x[0] == "rejected" for x in got))


class TestVlmOpinionOnDemand(WebuiBase):
    def test_high_confidence_cell_can_get_vlm_candidate(self):
        """高置信度且无 TARGET_FLAGS 的格也能按需触发 VLM 单格判读。"""
        from unittest import mock
        import cv2
        from feedback_engine import vlm as vlm_mod

        rec = self.ev["records"][2]
        self.assertEqual(rec["business_rule_flags"], [])
        rid = self.con.execute(
            "SELECT record_id FROM review_records WHERE batch_id=? AND field_name=? LIMIT 1",
            (self.batch_id, rec["field_name"]),
        ).fetchone()[0]
        _, _, port = self._start_server()

        buf = type("B", (), {"tobytes": lambda self: b"\xff\xd8\xff\xd9"})()
        with mock.patch.object(cv2, "resize", side_effect=lambda im, *a, **k: im), \
             mock.patch.object(cv2, "imencode", return_value=(True, buf)), \
             mock.patch.object(vlm_mod, "get_api_key", return_value="fake-key"), \
             mock.patch.object(vlm_mod, "encode_image_bytes", return_value="data:image/jpeg;base64,AA"), \
             mock.patch.object(vlm_mod, "_parse_opinion", return_value="PSH-H7"), \
             mock.patch.object(vlm_mod, "chat", return_value={"content": "{}"}):
            st, _, _, obj = self._request(port, "POST", "/api/record/vlm-opinion", {"record_id": rid})
        self.assertEqual(st, 200, obj)
        self.assertEqual(obj["data"]["value"], "PSH-H7")
        cands = json.loads(self.con.execute(
            "SELECT suggested_candidates FROM review_records WHERE record_id=?", (rid,)
        ).fetchone()[0])
        self.assertTrue(any(c.get("value") == "PSH-H7" for c in cands))


class TestInnerRecheckAutoVoid(unittest.TestCase):
    def test_empty_inner_recheck_keeps_pending(self):
        """用户 2026-12-31 要求：内缩重检无结果不再自动舍弃，格保持 pending 留人工。"""
        from unittest import mock
        import cv2
        import numpy as np
        from feedback_engine.db import initialize, open_db
        from feedback_engine.ingest import ingest_evidence

        tmp = Path(tempfile.mkdtemp(prefix="ocrhc_recheck_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        root = _make_root(tmp)
        store = root / "experiments" / "ocr_feedback" / "store"
        con = open_db(store)
        self.addCleanup(con.close)
        initialize(con)
        ev = _make_evidence(root)
        num = next(r for r in ev["records"] if r["field_type"] == "number")
        num["raw_ocr"] = "L"
        num["final_value"] = "L"
        num["suggested_candidates"] = [{"value": "", "source": "vlm:test", "reason": "VLM 判为空"}]
        res = ingest_evidence(con, root, ev, source_label="test")
        rid = con.execute(
            "SELECT record_id FROM review_records WHERE batch_id=? AND field_type='number' LIMIT 1",
            (res["batch_id"],),
        ).fetchone()[0]

        geom = webui_server.GeometryProvider(root, grids=_FakeGrids(root))
        srv = webui_server.create_server(root, store, port=0, geometry=geom)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        port = srv.server_address[1]
        empty_rec = lambda img: type("R", (), {"txts": [], "scores": []})()

        def fake_mod(self):
            return type("M", (), {"cv2": _FakeCv2(),
                                  "load_rec": staticmethod(lambda: empty_rec)})()

        with mock.patch.object(cv2, "resize", side_effect=lambda im, *a, **k: im),              mock.patch.object(_FakeGrids, "mod", fake_mod):
            body = json.dumps({"record_id": rid}).encode("utf-8")
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/record/recheck",
                                         data=body, headers={"Content-Type": "application/json"}, method="POST")
            obj = json.load(urllib.request.urlopen(req))
        self.assertNotIn("auto_rejected", obj["data"])
        self.assertEqual(obj["data"]["candidates"], [])
        # 格保持 pending，留在核对队列由人工决定（填值/NA 或舍弃）
        status = con.execute("SELECT review_status FROM review_records WHERE record_id=?", (rid,)).fetchone()[0]
        self.assertEqual(status, "pending")


class TestStatsPendingSummary(unittest.TestCase):
    """batch_summary 待核对口径：统计行隐藏的 pending 格不计入 pending_work。"""

    def test_batch_summary_excludes_stats_hidden_from_pending_work(self):
        from feedback_engine.db import initialize, open_db
        from feedback_engine.ingest import ingest_evidence

        tmp = Path(tempfile.mkdtemp(prefix="ocrhc_stats_sum_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        root = _make_root(tmp)
        store = root / "experiments" / "ocr_feedback" / "store"
        con = open_db(store)
        self.addCleanup(con.close)
        initialize(con)
        ev = _make_evidence(root)

        def clone(row, col, field, ftype, raw):
            r = copy.deepcopy(ev["records"][2])
            r["grid_row"] = row
            r["grid_col"] = col
            r["field_name"] = field
            r["field_type"] = ftype
            r["raw_ocr"] = raw
            r["original_value"] = raw
            r["final_value"] = raw
            r["business_rule_flags"] = []
            r["confidence"] = 0.99
            r["suggested_candidates"] = []
            x0 = 100 + int(col) * 50
            y0 = 200 + int(row) * 30
            r["bbox"] = [x0, y0, x0 + 40, y0 + 20]
            return r

        # 行30：真实数据行（工号/炉号已填、有检验数量）→ 计入待核对
        ev["records"].append(clone(30, 0, "镀膜工号", "text", "2E"))
        ev["records"].append(clone(30, 1, "炉号", "text", "4"))
        ev["records"].append(clone(30, 5, "检验数量", "number", "24"))
        # 行31：表尾统计行（工号炉号全空、无核心数字格——含数字会被守卫保护）→ 隐藏
        ev["records"].append(clone(31, 0, "镀膜工号", "text", "_"))
        ev["records"].append(clone(31, 1, "炉号", "text", "_"))
        ev["records"].append(clone(31, 2, "订单编号", "text", "防硝膜"))
        res = ingest_evidence(con, root, ev, source_label="test")
        bid = res["batch_id"]
        data = webui_server.batch_summary(con, bid)
        # 与 records 接口同一标记口径，核对隐藏集合
        rows = [dict(r) for r in con.execute(
            "SELECT record_id, image_path, grid_row, field_name, raw_ocr, final_value "
            "FROM review_records WHERE batch_id=? AND review_status='pending'", (bid,))]
        webui_server._mark_stats_rows(rows)
        marked_ids = {it["record_id"] for it in rows if it.get("stats_row")}
        b_rec = con.execute(
            "SELECT record_id FROM review_records WHERE batch_id=? AND grid_row=31 AND grid_col=2", (bid,)
        ).fetchone()[0]
        self.assertIn(b_rec, marked_ids)
        self.assertEqual(data["stats_pending"], len(marked_ids))
        self.assertGreaterEqual(data["stats_pending"], 3)
        self.assertEqual(data["pending_work"], data["pending"] - data["deferred"] - len(marked_ids))
        self.assertLess(data["pending_work"], data["pending"] - data["deferred"])
        con.close()


class TestAutoNa(unittest.TestCase):
    """OCR 与 VLM 均判空 → 一键/自动 tag NA（空值不进训练，留审计可撤销）。"""

    @staticmethod
    def _clone(ev, row, col, raw, candidates=None):
        r = copy.deepcopy(ev["records"][2])
        r.update(
            grid_row=row, grid_col=col, field_name="检验数量", field_type="number",
            raw_ocr=raw, original_value=raw, final_value=raw,
            business_rule_flags=[], confidence=0.99,
            suggested_candidates=candidates if candidates is not None else [],
        )
        x0 = 100 + int(col) * 50
        y0 = 200 + int(row) * 30
        r["bbox"] = [x0, y0, x0 + 40, y0 + 20]
        return r

    def _setup(self):
        from feedback_engine.db import initialize, open_db
        from feedback_engine.ingest import ingest_evidence

        tmp = Path(tempfile.mkdtemp(prefix="ocrhc_autona_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        root = _make_root(tmp)
        con = open_db(root / "experiments" / "ocr_feedback" / "store")
        self.addCleanup(con.close)
        initialize(con)
        ev = _make_evidence(root)
        empty_vlm = [{"value": "", "source": "vlm:test", "reason": "VLM 判为空"}]
        value_vlm = [{"value": "8", "source": "vlm:test", "reason": "VLM 判读"}]
        ev["records"].append(self._clone(ev, 40, 0, "_", empty_vlm))  # 空 + VLM 空 → NA
        ev["records"].append(self._clone(ev, 41, 0, "-", []))         # 空 + 无 VLM → NA
        ev["records"].append(self._clone(ev, 42, 0, "_", value_vlm))  # 空但 VLM 有值 → 不标
        ev["records"].append(self._clone(ev, 43, 0, "L", empty_vlm))  # OCR 非空 → 不标
        res = ingest_evidence(con, root, ev, source_label="test")
        return root, con, res["batch_id"]

    def test_auto_tag_na_only_when_ocr_and_vlm_empty(self):
        from feedback_engine import recognition_rules as rr

        root, con, bid = self._setup()
        res = rr.auto_tag_na(con, root, bid)
        self.assertEqual(res["tagged"], 2)
        for gr, expect_status in ((40, "corrected"), (41, "corrected"),
                                  (42, "pending"), (43, "pending")):
            row = con.execute(
                "SELECT final_value, review_status, reviewer FROM review_records "
                "WHERE batch_id=? AND grid_row=? AND field_name='检验数量'", (bid, gr)
            ).fetchone()
            self.assertEqual(row["review_status"], expect_status, gr)
            if expect_status != "pending":
                self.assertEqual(row["final_value"], "NA")
                self.assertEqual(row["reviewer"], "workbuddy:auto_na")
                ev = con.execute(
                    "SELECT payload FROM review_events WHERE record_id = "
                    "(SELECT record_id FROM review_records WHERE batch_id=? AND grid_row=? AND field_name='检验数量') "
                    "AND event_type='corrected' ORDER BY event_id DESC LIMIT 1", (bid, gr)
                ).fetchone()
                self.assertIn("OCR 与 VLM 均判空", ev["payload"])
        # 幂等：重复调用不再标记
        self.assertEqual(rr.auto_tag_na(con, root, bid)["tagged"], 0)

    def test_auto_na_endpoint_with_selected_ids(self):
        import json
        import threading
        import urllib.request
        from feedback_engine.webui import server as webui_server

        root, con, bid = self._setup()
        geom = webui_server.GeometryProvider(root, grids=_FakeGrids(root))
        srv = webui_server.create_server(root, root / "experiments" / "ocr_feedback" / "store",
                                         port=0, geometry=geom)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        rid = con.execute(
            "SELECT record_id FROM review_records WHERE batch_id=? AND grid_row=40 AND field_name='检验数量'",
            (bid,),
        ).fetchone()[0]
        before = con.execute(
            "SELECT COUNT(*) FROM review_records WHERE batch_id=? AND review_status='pending'", (bid,)
        ).fetchone()[0]
        body = json.dumps({"record_ids": [rid]}).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{srv.server_address[1]}/api/batch/{bid}/auto-na",
            data=body, headers={"Content-Type": "application/json"}, method="POST",
        )
        obj = json.load(urllib.request.urlopen(req))
        self.assertEqual(obj["data"]["tagged"], 1)
        self.assertEqual(obj["data"]["summary"]["pending"], before - 1)


class TestUploadFormatSidecar(unittest.TestCase):
    def test_source_format_reads_upload_sidecar(self):
        tmp = Path(tempfile.mkdtemp(prefix="ocrhc_fmt_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        base = tmp / "runs" / "webui_uploads" / "20261230_090000_up_test"
        cat = base / "加硬生产记录表"
        cat.mkdir(parents=True)
        jpg = "runs/webui_uploads/20261230_090000_up_test/加硬生产记录表/a.jpg"
        pdf = "runs/webui_uploads/20261230_090000_up_test/加硬生产记录表/b.jpg"
        (base / "upload_formats.json").write_text(
            json.dumps({jpg: "jpg", pdf: "pdf"}), encoding="utf-8"
        )
        self.assertEqual(
            webui_server._source_format(tmp, "runs/webui_uploads/20261230_090000_up_test/加硬生产记录表",
                                        [{"rel_path": pdf}]),
            "pdf",
        )
        self.assertEqual(
            webui_server._source_format(tmp, "runs/webui_uploads/20261230_090000_up_test/加硬生产记录表",
                                        [{"rel_path": jpg}, {"rel_path": pdf}]),
            "mixed",
        )
        self.assertEqual(webui_server._source_format(tmp, "runs/src", [{"rel_path": jpg}]), "jpg")


class TestUploadControls(unittest.TestCase):
    def test_pause_resume_cancel_api(self):
        tmp = Path(tempfile.mkdtemp(prefix="ocrhc_ctrl_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        root = _make_root(tmp)
        store = root / "experiments" / "ocr_feedback" / "store"
        con = open_db(store)
        self.addCleanup(con.close)
        initialize(con)
        geom = webui_server.GeometryProvider(root, grids=_FakeGrids(root))
        srv = webui_server.create_server(root, store, port=0, geometry=geom)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        port = srv.server_address[1]

        ctrl = webui_server._UploadControl()
        job_id = "up_ctrl_test"
        job = {
            "job_id": job_id, "control": ctrl, "status": "running",
            "stage": "recognize", "message": "识别中", "paused": False,
        }
        with webui_server._UPLOAD_JOBS_LOCK:
            webui_server._UPLOAD_JOBS[job_id] = job
        self.addCleanup(webui_server._UPLOAD_JOBS.pop, job_id, None)

        def post(action):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/upload/{job_id}/{action}",
                data=b"{}", headers={"Content-Type": "application/json"}, method="POST",
            )
            return json.load(urllib.request.urlopen(req))

        self.assertTrue(post("pause")["ok"])
        self.assertTrue(json.load(urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/upload/{job_id}"
        ))["data"]["paused"])
        self.assertTrue(post("resume")["ok"])
        self.assertFalse(ctrl.paused)
        self.assertTrue(post("cancel")["ok"])
        self.assertTrue(ctrl.cancelled)
        with self.assertRaises(webui_server._UploadCancelled):
            ctrl.checkpoint()


class TestUploadWorkerPauseCancel(WebuiBase):
    def test_pause_resume_and_cancel_during_recognition(self):
        from unittest import mock
        import base64
        import time
        from evidence import ocr_adapter
        from feedback_engine import ingest as ingest_mod, memory as memory_mod

        _, _, port = self._start_server()

        def fake_run_adapter(root, src, out, evidence_path, mod=None, before_image=None):
            (out.parent).mkdir(parents=True, exist_ok=True)
            out.mkdir(parents=True, exist_ok=True)
            for i in range(4):
                if before_image:
                    before_image("fake.jpg", i, 4)
                time.sleep(0.05)
            return {"images": [], "records": []}, {"elapsed_seconds": 0.2, "images": 4, "records": 0}

        def fake_ingest(con, root, ev, source_label=""):
            return {"batch_id": "b_fake_upload", "records_total": 0, "idempotent": False}

        def get_job(jid):
            return json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/upload/{jid}"))["data"]

        def post(path, body=None):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(body or {}).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            return json.load(urllib.request.urlopen(req))

        upload_body = {"category": "hard", "files": [
            {"name": "a.jpg", "data_b64": base64.b64encode(b"fake-jpg").decode("ascii")}
        ]}
        with mock.patch.object(ocr_adapter, "run_adapter", side_effect=fake_run_adapter), \
             mock.patch.object(ingest_mod, "ingest_evidence", side_effect=fake_ingest), \
             mock.patch.object(memory_mod, "apply_memory_to_batch", return_value={}):
            jid = post("/api/upload", upload_body)["data"]["job_id"]
            for _ in range(40):
                if get_job(jid).get("stage") == "recognize":
                    break
                time.sleep(0.02)
            self.assertTrue(post(f"/api/upload/{jid}/pause")["ok"])
            time.sleep(0.35)
            paused = get_job(jid)
            self.assertTrue(paused["paused"])
            self.assertIn("已打断", paused["message"])
            self.assertTrue(post(f"/api/upload/{jid}/resume")["ok"])
            for _ in range(80):
                if get_job(jid)["status"] in ("done", "error"):
                    break
                time.sleep(0.02)
            self.assertEqual(get_job(jid)["status"], "done")

            jid2 = post("/api/upload", upload_body)["data"]["job_id"]
            for _ in range(40):
                if get_job(jid2).get("stage") == "recognize":
                    break
                time.sleep(0.02)
            self.assertTrue(post(f"/api/upload/{jid2}/pause")["ok"])
            self.assertTrue(post(f"/api/upload/{jid2}/cancel")["ok"])
            for _ in range(80):
                if get_job(jid2)["status"] in ("cancelled", "error"):
                    break
                time.sleep(0.02)
            self.assertEqual(get_job(jid2)["status"], "cancelled")
            self.assertEqual(get_job(jid2)["batch_id"], None)


class TestUploadSession(WebuiBase):
    def test_session_chunked_flow(self):
        """逐文件会话上传：create → file×N → start；未知会话报错；可取消。"""
        from unittest import mock
        import base64
        import time as _time
        from evidence import ocr_adapter
        from feedback_engine import ingest as ingest_mod, memory as memory_mod

        _, _, port = self._start_server()
        b64 = base64.b64encode(b"fake-jpg").decode("ascii")

        def post(path, body=None):
            return self._request(port, "POST", path, body or {})

        st, _, _, obj = post("/api/upload/session", {"category": "hard"})
        self.assertEqual(st, 200)
        sid = obj["data"]["session_id"]
        st, _, _, obj = post("/api/upload/session", {"category": "bad"})
        self.assertNotEqual(st, 200)

        st, _, _, obj = post(f"/api/upload/session/{sid}/file", {"name": "a.jpg", "data_b64": b64})
        self.assertEqual(obj["data"]["received"], 1)
        st, _, _, obj = post(f"/api/upload/session/{sid}/file", {"name": "b.jpg", "data_b64": b64})
        self.assertEqual(obj["data"]["received"], 2)

        st, _, _, obj = post("/api/upload/session/us_missing/file", {"name": "x.jpg", "data_b64": b64})
        self.assertNotEqual(st, 200)

        def fake_run_adapter(root, src, out, evidence_path, mod=None, before_image=None):
            out.mkdir(parents=True, exist_ok=True)
            return {"images": [], "records": []}, {"elapsed_seconds": 0.01, "images": 2, "records": 0}

        def fake_ingest(con, root, ev, source_label=""):
            return {"batch_id": "b_fake_session", "records_total": 0, "idempotent": False}

        with mock.patch.object(ocr_adapter, "run_adapter", side_effect=fake_run_adapter), \
             mock.patch.object(ingest_mod, "ingest_evidence", side_effect=fake_ingest), \
             mock.patch.object(memory_mod, "apply_memory_to_batch", return_value={}):
            st, _, _, obj = post(f"/api/upload/session/{sid}/start", {})
            self.assertEqual(st, 200)
            jid = obj["data"]["job_id"]
            self.assertEqual(obj["data"]["file_count"], 2)
            for _ in range(80):
                data = json.load(urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/upload/{jid}"))["data"]
                if data["status"] in ("done", "error"):
                    break
                _time.sleep(0.02)
            self.assertEqual(data["status"], "done")

        # start 后会话已消费；再 start 同一会话 → 报错
        st, _, _, _obj = post(f"/api/upload/session/{sid}/start", {})
        self.assertNotEqual(st, 200)

        # 取消未 start 的会话
        st, _, _, obj = post("/api/upload/session", {"category": "daily"})
        sid2 = obj["data"]["session_id"]
        st, _, _, obj = post(f"/api/upload/session/{sid2}/cancel", {})
        self.assertTrue(obj["data"]["cancelled"])
        st, _, _, _obj = post(f"/api/upload/session/{sid2}/file", {"name": "c.jpg", "data_b64": b64})
        self.assertNotEqual(st, 200)


class TestDiameterSymbolNormalize(WebuiBase):
    """直径符号变体（φ/⌀/∅/ø/￠）统一归一成 Ø：校验放行、入库统一、直径派生生效。"""

    def test_validation_accepts_variants(self):
        v = webui_server._validate_field_value
        for val in ("SEE-197 Ø65", "SEE-197 φ65", "SEE-197 ⌀70", "SEE-197 ∅75",
                    "SEE-197 ø60", "SEE-197 ￠65"):
            self.assertIsNone(v(None, "订单编号", "text", val), val)
        self.assertIsNotNone(v(None, "订单编号", "text", "SEE-197 #65"))

    def test_norm_diameter_symbol_scope(self):
        f = webui_server._norm_diameter_symbol
        self.assertEqual(f("订单编号", "SEE-197 ∅65"), "SEE-197 Ø65")
        self.assertEqual(f("镜片种类", "MR-8φ65"), "MR-8Ø65")
        # 其余字段不动：炉号里的 ∅ 不是直径语义
        self.assertEqual(f("炉号", "2∅"), "2∅")
        self.assertEqual(f("订单编号", "SEE-197"), "SEE-197")

    def test_decide_submit_normalizes_value(self):
        rid = next(r["record_id"] for r in self.records if r["field_name"] == "订单编号")
        srv, _host, port = self._start_server()
        st, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {
            "record_id": rid, "action": "submit", "value": "SEE-197 φ65",
            "reason": "t", "strict_validation": True,
        })
        self.assertEqual(st, 200, obj)
        fv = self.con.execute(
            "SELECT final_value FROM review_records WHERE record_id=?", (rid,)
        ).fetchone()[0]
        self.assertEqual(fv, "SEE-197 Ø65")

    def test_decide_confirm_normalizes_stored_value(self):
        rid = next(r["record_id"] for r in self.records if r["field_name"] == "订单编号")
        self.con.execute(
            "UPDATE review_records SET final_value='SEE-197 ∅65' WHERE record_id=?", (rid,)
        )
        self.con.commit()
        srv, _host, port = self._start_server()
        st, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {
            "record_id": rid, "action": "confirm", "strict_validation": True,
        })
        self.assertEqual(st, 200, obj)
        fv = self.con.execute(
            "SELECT final_value FROM review_records WHERE record_id=?", (rid,)
        ).fetchone()[0]
        self.assertEqual(fv, "SEE-197 Ø65")

    def test_parse_diameter_variants(self):
        prod_scripts = PROJECT_ROOT / "production" / "加硬表识别" / "scripts"
        sys.path.insert(0, str(prod_scripts))
        try:
            import day_rules  # noqa: E402
            for sym in ("￠", "φ", "Φ", "ϕ", "⌀", "∅", "ø", "Ø"):
                self.assertEqual(day_rules.parse_diameter(f"SEE-197 {sym}65"), "￠65", sym)
            # 裸两位后缀也能兜底（item59 规则），带符号只是更明确的直径标注
            self.assertEqual(day_rules.parse_diameter("SEE-197 65"), "￠65")
            self.assertIsNone(day_rules.parse_diameter("SEE-197"))
        finally:
            sys.path.remove(str(prod_scripts))


class TestPdfRender(unittest.TestCase):
    def test_pdf_to_jpegs_multi_page(self):
        import pymupdf
        doc = pymupdf.open()
        for _ in range(2):
            p = doc.new_page(width=842, height=595)
            p.insert_text((72, 72), "OCR-HC")
        raw = doc.tobytes()
        doc.close()
        with tempfile.TemporaryDirectory() as td:
            out = webui_server.FeedbackWebHandler._pdf_to_jpegs(
                None, raw, "scan", Path(td), dpi=150
            )
            self.assertEqual(len(out), 2)
            self.assertTrue(all(p.is_file() and p.stat().st_size > 100 for p in out))
            self.assertEqual([p.name for p in out], ["scan_p1.jpg", "scan_p2.jpg"])


class TestRemarkNumberExtract(WebuiBase):
    """数字格备注噪声（粘：3 / 破92）：识别端只取数字、校验放行、复核框预填纯数字。"""

    def _prod_day_rules(self):
        prod = PROJECT_ROOT / "production" / "加硬表识别" / "scripts"
        if str(prod) not in sys.path:
            sys.path.insert(0, str(prod))
        import day_rules
        return day_rules

    def test_parse_qty_extracts_number_from_remark(self):
        dr = self._prod_day_rules()
        self.assertEqual(dr.parse_qty("粘：3"), 3.0)
        self.assertEqual(dr.parse_qty("破92"), 92.0)
        self.assertEqual(dr.parse_qty("粘：3.5"), 3.5)
        self.assertIsNone(dr.parse_qty("粘：3补5"))  # 多簇歧义不猜
        self.assertIsNone(dr.parse_qty("粘："))

    def test_extract_remark_number_bounds(self):
        dr = self._prod_day_rules()
        self.assertIsNone(dr.extract_remark_number("99999"))  # 超单格上限
        self.assertIsNone(dr.extract_remark_number("3.55"))   # 非 x.5
        self.assertEqual(dr.extract_remark_number("粘：3"), 3.0)

    def test_validate_number_accepts_remark_noise(self):
        from feedback_engine import recognition_rules as rr
        self.assertIsNone(rr.validate_column_value("检验数量", "number", "粘：3"))
        self.assertIsNone(rr.validate_column_value("检验数量", "number", "破92"))
        self.assertIsNone(rr.validate_column_value("检验数量", "number", "粘：3.5"))
        self.assertIsNotNone(rr.validate_column_value("检验数量", "number", "粘：3补5"))
        self.assertIsNotNone(rr.validate_column_value("检验数量", "number", "粘：3.55"))

    def test_build_records_prefills_number(self):
        from types import SimpleNamespace as NS
        from evidence.ocr_adapter import build_records
        dr = self._prod_day_rules()
        mod = NS(COLS=["镜片种类", "新片投产"], NUM_COLS={"新片投产"},
                 parse_number=dr.parse_qty)
        img = self.root / "runs" / "src" / "生产记录表1127夜班.jpg"
        ex = {
            "kind": "hard",
            "path": str(img),
            "result": {"rows": [{"row": 1, "cells": {
                "新片投产": {"text": "粘：3", "conf": 0.93, "agree": True, "num": 3.0},
            }}]},
            "calls": [{"text": "粘：3", "conf": 0.93, "agree": True,
                       "raw": [NS(txts=["粘：3"], scores=[0.93])]}],
        }
        recs = build_records([ex], mod, self.root)
        self.assertEqual(len(recs), 1)
        r = recs[0]
        self.assertEqual(r["raw_ocr"], "粘：3")
        self.assertEqual(r["rule_value"], "3")
        self.assertEqual(r["suggested_candidates"][0]["value"], "3")
        self.assertEqual(r["suggested_candidates"][0]["source"], "rule:number_extract")
        self.assertEqual(r["business_rule_flags"], [])

    def test_decide_submit_accepts_remark_number(self):
        rid = next(r["record_id"] for r in self.records if r["field_name"] == "新片投产")
        srv, _host, port = self._start_server()
        st, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {
            "record_id": rid, "action": "submit", "value": "粘：3",
            "reason": "t", "strict_validation": True,
        })
        self.assertEqual(st, 200, obj)

    def test_parse_ab_sum(self):
        dr = self._prod_day_rules()
        self.assertEqual(dr.parse_ab_sum("126/7.5"), 133.5)
        self.assertEqual(dr.parse_ab_sum("126/7-5"), 133.5)  # 小数点被 OCR 读成 '-'
        self.assertEqual(dr.parse_ab_sum("117/15"), 132.0)
        self.assertEqual(dr.parse_ab_sum("118∕10"), 128.0)   # 全角斜线
        self.assertIsNone(dr.parse_ab_sum("126/"))           # 单侧缺失不猜
        self.assertIsNone(dr.parse_ab_sum("a/b"))
        self.assertIsNone(dr.parse_ab_sum("126/7.5/3"))
        self.assertEqual(dr.parse_qty("126/7-5"), 133.5)

    def test_validate_number_accepts_ab_form(self):
        from feedback_engine import recognition_rules as rr
        self.assertIsNone(rr.validate_column_value("检验数量", "number", "126/7.5"))
        self.assertIsNone(rr.validate_column_value("检验数量", "number", "126/7-5"))
        self.assertIsNone(rr.validate_column_value("检验数量", "number", "117/15"))
        self.assertIsNotNone(rr.validate_column_value("检验数量", "number", "126/"))
        self.assertIsNotNone(rr.validate_column_value("检验数量", "number", "a/b"))

    def test_build_records_ab_form_keeps_raw(self):
        from types import SimpleNamespace as NS
        from evidence.ocr_adapter import build_records
        dr = self._prod_day_rules()
        mod = NS(COLS=["镜片种类", "新片投产"], NUM_COLS={"新片投产"},
                 parse_number=dr.parse_qty)
        img = self.root / "runs" / "src" / "生产记录表1127夜班.jpg"
        ex = {
            "kind": "hard",
            "path": str(img),
            "result": {"rows": [{"row": 1, "cells": {
                "新片投产": {"text": "126/7-5", "conf": 0.93, "agree": True, "num": 133.5},
            }}]},
            "calls": [{"text": "126/7-5", "conf": 0.93, "agree": True,
                       "raw": [NS(txts=["126/7-5"], scores=[0.93])]}],
        }
        recs = build_records([ex], mod, self.root)
        r = recs[0]
        # A/B 形式：标注按原文保留，不预填和值；num=A+B → 不打 NUM_UNPARSEABLE
        self.assertEqual(r["raw_ocr"], "126/7-5")
        self.assertIsNone(r["rule_value"])
        self.assertEqual(r["suggested_candidates"], [])
        self.assertEqual(r["business_rule_flags"], [])

    def test_decide_submit_accepts_ab_form(self):
        rid = next(r["record_id"] for r in self.records if r["field_name"] == "新片投产")
        srv, _host, port = self._start_server()
        st, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {
            "record_id": rid, "action": "submit", "value": "126/7-5",
            "reason": "t", "strict_validation": True,
        })
        self.assertEqual(st, 200, obj)


class TestFurnaceRule(WebuiBase):
    """炉号新口径（2026-12-31）：`、` 分隔、单炉 1~20、最多 4 个、允许「无」，横向多读一点。"""

    def setUp(self):
        from unittest import mock
        orig_make = _make_evidence

        def make_with_furnace(root):
            ev = orig_make(root)
            tpl = next(r for r in ev["records"] if r["field_type"] == "text")
            fr = copy.deepcopy(tpl)
            fr.update({
                "field_name": "炉号", "field_type": "text", "grid_row": 5, "grid_col": 1,
                "raw_ocr": "8.7", "original_value": "8.7", "final_value": "8.7",
                "rule_value": None, "suggested_candidates": [], "business_rule_flags": [],
                "bbox": [150, 350, 190, 370],
            })
            ev["records"].append(fr)
            return ev

        with mock.patch.dict(globals(), {"_make_evidence": make_with_furnace}):
            super().setUp()
        self.furnace_rid = self.con.execute(
            "SELECT record_id FROM review_records WHERE batch_id=? AND field_name='炉号'",
            (self.batch_id,),
        ).fetchone()[0]

    def test_parse_furnace_value_and_validation(self):
        from feedback_engine import recognition_rules as rr
        f = rr.parse_furnace_value
        for val in ("7", "7、8", "2、5、11、20", "无"):
            self.assertEqual(f(val), val, val)
            self.assertIsNone(webui_server._validate_field_value(None, "炉号", "text", val), val)
        # OCR 把小顿号读成点/逗号/空格：兼容并归一成「、」
        self.assertEqual(f("8.7"), "8、7")
        self.assertEqual(f("2, 5、11.20"), "2、5、11、20")
        self.assertIsNone(webui_server._validate_field_value(None, "炉号", "text", "8.7"))
        for bad in ("21", "0", "107", "127", "2、3、4、5、6", "9F", "无7", "7、21", "7/8"):
            self.assertIsNone(f(bad), bad)
            self.assertIsNotNone(webui_server._validate_field_value(None, "炉号", "text", bad), bad)

    def test_norm_furnace_value_scope(self):
        f = webui_server._norm_furnace_value
        self.assertEqual(f("炉号", "8.7"), "8、7")
        self.assertEqual(f("炉号", "无"), "无")
        self.assertEqual(f("炉号", "21"), "21")  # 不合规原样返回，交由校验拦截
        self.assertEqual(f("订单编号", "8.7"), "8.7")

    def test_decide_submit_normalizes_and_rejects_over_limit(self):
        rid = self.furnace_rid
        _srv, _host, port = self._start_server()
        st, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {
            "record_id": rid, "action": "submit", "value": "8.7",
            "reason": "t", "strict_validation": True,
        })
        self.assertEqual(st, 200, obj)
        fv = self.con.execute("SELECT final_value FROM review_records WHERE record_id=?", (rid,)).fetchone()[0]
        self.assertEqual(fv, "8、7")

        st, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {
            "record_id": rid, "action": "submit", "value": "21",
            "reason": "t", "strict_validation": True,
        })
        self.assertEqual(st, 409, obj)

    def test_decide_confirm_normalizes_stored_value(self):
        rid = self.furnace_rid
        self.con.execute("UPDATE review_records SET final_value='2.5.11' WHERE record_id=?", (rid,))
        self.con.commit()
        _srv, _host, port = self._start_server()
        st, _ct, _tx, obj = self._request(port, "POST", "/api/decide", {
            "record_id": rid, "action": "confirm", "strict_validation": True,
        })
        self.assertEqual(st, 200, obj)
        fv = self.con.execute("SELECT final_value FROM review_records WHERE record_id=?", (rid,)).fetchone()[0]
        self.assertEqual(fv, "2、5、11")

    def test_prod_parse_furnace_and_wide_retry(self):
        """生产端：标准裁图已合规不覆盖；不合规且非空格时横向外扩重读。"""
        prod_scripts = PROJECT_ROOT / "production" / "加硬表识别" / "scripts"
        sys.path.insert(0, str(prod_scripts))
        try:
            import day_rules
            import recognize
            self.assertEqual(day_rules.parse_furnace_value("7、8"), "7、8")
            self.assertEqual(day_rules.parse_furnace_value("无"), "无")
            self.assertIsNone(day_rules.parse_furnace_value("21"))
            self.assertIsNone(day_rules.parse_furnace_value("2、3、4、5、6"))

            from unittest import mock
            calls = []

            class _FakeImg:
                shape = (100, 500, 3)

                def __getitem__(self, key):
                    ys, xs = key
                    w = (xs.stop or 500) - (xs.start or 0)
                    calls.append(w)
                    return w  # 仅用于记录裁图宽度

            def fake_cell_text(_rec, crop):
                return ("7、14" if crop > 110 else "7.14k.", 0.9, True)

            # 标准裁图 x1-x0=110 → 不合规；外扩后变宽 → 合规结果生效
            with mock.patch.object(recognize, "cell_text", side_effect=fake_cell_text):
                got = recognize._furnace_cell_text(None, _FakeImg(), 10, 40, 100, 210)
            self.assertEqual(got[0], "7、14")
            self.assertEqual(calls, [110, 132])  # 10% 外扩（每侧 11px）即命中，不继续扩 18%

            # 标准裁图已合规：即使外扩结果不同也不覆盖
            calls.clear()
            with mock.patch.object(recognize, "cell_text",
                                   side_effect=lambda _r, c: ("7.14" if c > 110 else "7、14", 0.9, True)):
                got_ok = recognize._furnace_cell_text(None, _FakeImg(), 10, 40, 100, 210)
            self.assertEqual(got_ok[0], "7、14")
            self.assertEqual(calls, [110])

            # 空格基准不触发外扩（避免邻列数字串入）
            calls.clear()
            with mock.patch.object(recognize, "cell_text",
                                   side_effect=lambda _r, c: ("1" if c > 110 else "_", 0.9, True)):
                got_blank = recognize._furnace_cell_text(None, _FakeImg(), 10, 40, 100, 210)
            self.assertEqual(got_blank[0], "_")
            self.assertEqual(calls, [110])
        finally:
            sys.path.remove(str(prod_scripts))

    def test_recheck_expands_horizontally_for_furnace(self):
        import cv2
        from unittest import mock
        rid = self.furnace_rid
        geom = webui_server.GeometryProvider(self.root, grids=_FakeGrids(self.root))
        srv = webui_server.create_server(self.root, self.store, port=0, geometry=geom)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        port = srv.server_address[1]

        def fake_mod(self):
            return type("M", (), {
                "cv2": _FakeCv2(),
                "load_rec": staticmethod(lambda: (lambda _img: type(
                    "R", (), {"txts": ["8.7", "无"], "scores": [0.92, 0.5]})())),
            })()

        with mock.patch.object(cv2, "resize", side_effect=lambda im, *a, **k: im), \
             mock.patch.object(_FakeGrids, "mod", fake_mod):
            st, _ct, _tx, obj = self._request(port, "POST", "/api/record/recheck", {"record_id": rid})
        self.assertEqual(st, 200, obj)
        data = obj["data"]
        # 原始 bbox [100+col*50, 200+row*30, +40, +20]；炉号横向外扩 6px，纵向内缩
        x0, y0, x1, y1 = data["bbox"]
        ix0, iy0, ix1, iy1 = data["inner_bbox"]
        self.assertLess(ix0, x0)
        self.assertGreater(ix1, x1)
        self.assertGreater(iy0, y0)
        self.assertLess(iy1, y1)
        self.assertEqual(data["candidates"][0]["value"], "8、7")


class TestOrderWide(WebuiBase):
    """订单编号长订单名写出格：扁长框覆盖右侧镜片种类区域，列结构与落库 bbox 不变。"""

    def setUp(self):
        from unittest import mock
        orig_make = _make_evidence

        def make_with_order(root):
            ev = orig_make(root)
            tpl = next(r for r in ev["records"] if r["field_type"] == "text")
            order = copy.deepcopy(tpl)
            order.update({
                "field_name": "订单编号", "field_type": "text", "grid_row": 5, "grid_col": 2,
                "raw_ocr": "700_043N++pllls", "original_value": "700_043N++pllls",
                "final_value": "700_043N++pllls", "rule_value": None,
                "suggested_candidates": [], "business_rule_flags": [],
                "bbox": [200, 350, 240, 370],
            })
            ev["records"].append(order)
            return ev

        with mock.patch.dict(globals(), {"_make_evidence": make_with_order}):
            super().setUp()
        self.order_rid = self.con.execute(
            "SELECT record_id FROM review_records WHERE batch_id=? AND field_name='订单编号'",
            (self.batch_id,),
        ).fetchone()[0]

    def test_order_wide_bbox_helper(self):
        f = webui_server._order_wide_bbox
        self.assertEqual(f([200, 350, 240, 370]), [200, 350, 360, 370])  # pad 下限 120
        self.assertEqual(f([200, 350, 500, 370], 560), [200, 350, 560, 370])  # 不越图宽
        self.assertEqual(f([200, 350, 500, 370]), [200, 350, 800, 370])  # pad = 格宽 300
        self.assertEqual(f([200, 350, 600, 370]), [200, 350, 920, 370])  # pad 上限 320

    def test_recheck_order_wide_keeps_bbox_and_offers_long_candidate(self):
        import cv2
        from unittest import mock
        geom = webui_server.GeometryProvider(self.root, grids=_FakeGrids(self.root))
        srv = webui_server.create_server(self.root, self.store, port=0, geometry=geom)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        port = srv.server_address[1]

        def fake_mod(self):
            return type("M", (), {
                "cv2": _FakeCv2(),
                "load_rec": staticmethod(lambda: (lambda _img: type(
                    "R", (), {"txts": ["700-043n++ pls$651.6018"], "scores": [0.63]})())),
            })()

        with mock.patch.object(cv2, "resize", side_effect=lambda im, *a, **k: im), \
             mock.patch.object(_FakeGrids, "mod", fake_mod):
            st, _ct, _tx, obj = self._request(port, "POST", "/api/record/recheck",
                                              {"record_id": self.order_rid})
        self.assertEqual(st, 200, obj)
        data = obj["data"]
        x0, y0, x1, y1 = data["bbox"]
        ix0, iy0, ix1, iy1 = data["inner_bbox"]
        self.assertEqual(data["bbox"], [100, 410, 140, 430])  # 落库 bbox（提取期几何）未改
        self.assertEqual(ix0, x0)
        self.assertEqual(ix1, x1 + 120)  # 向右扩约一列
        self.assertGreater(iy0, y0)
        self.assertLess(iy1, y1)
        self.assertEqual(data["candidates"][0]["value"], "700-043n++ pls$651.6018")

    def test_production_wide_text_becomes_candidate_only(self):
        from evidence import ocr_adapter
        mod = type("M", (), {
            "PROFILES": {"B": {"cols": ["订单编号", "镜片种类"]}},
            "NUM_SET": {"B": set()},
            "parse_number": staticmethod(lambda _t: None),
        })()
        tagged = ocr_adapter._TaggedStr("700_043N++pllls")
        call = {"text": "700_043N++pllls", "conf": 0.6, "agree": False, "raw": []}
        ex = {
            "kind": "daily",
            "path": self.root / "runs" / "src" / "1222-1.jpg",
            "calls": [call],
            "result": {"rows": [{
                "row": 1,
                "cells": {"订单编号": {
                    "text": tagged, "conf": 0.6, "agree": False, "num": None,
                    "wide_text": "700-043n++ pls$651.6018", "wide_conf": 0.71,
                }},
            }]},
        }
        recs = ocr_adapter.build_records([ex], mod, self.root)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["raw_ocr"], "700_043N++pllls")
        wide = [c for c in recs[0]["suggested_candidates"] if c["source"] == "rule:order_wide"]
        self.assertEqual(len(wide), 1)
        self.assertEqual(wide[0]["value"], "700-043n++ pls$651.6018")
