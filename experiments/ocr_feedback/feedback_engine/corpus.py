"""Correction corpus: save cell crops + truth for every human decision (Web UI §B).

Every WebUI decision of type confirm / submit / keep-original triggers
``CorpusRecorder.record`` after the decision is committed:

- crop the decided cell from the source image using the grid lines produced by
  the production ``recognize.py`` (hard: lines_v2 + fix_lines; daily:
  daily_lines + detect_col_shift) and the exact same bbox logic as VLM crops;
- write ``runs/corpus/<batch_id>/<record_id>.jpg`` (the @2x upscale was removed
  2026-12-28: only the border-line 1/L recheck crops its own centre image);
- upsert one row per record_id in ``runs/corpus/manifest.csv`` (idempotent:
  a superseding decision replaces the existing row instead of appending);
- if the grid/bbox cannot be found, return a warning and skip (never block the
  decision, which is already committed in the store).

Everything stays on local disk; nothing is uploaded anywhere.

The module is importable with stdlib only; cv2/recognize are loaded lazily
through ``vlm._GridCache`` when a crop is actually recorded.
"""

from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
import tempfile
import threading
from pathlib import Path

from .paths import resolve_under_root
from .vlm import _GridCache

CORPUS_REL = "runs/corpus"
MANIFEST_NAME = "manifest.csv"
MANIFEST_FIELDS = (
    "record_id",
    "batch",
    "field",
    "truth",
    "recorder",
    "date",
    "crop_path",
    "decision_source",
)

_MANIFEST_LOCK = threading.Lock()
_DATE_RE = re.compile(r"(?:生产记录表|检验日报表)(\d{2})(\d{2})")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")


def _parse_json(text, default):
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def date_from_image_path(image_path: str) -> str:
    """Best-effort form date (MM.DD) from the source image filename.

    Examples: ``生产记录表1127夜班.jpg`` -> ``11.27``;
    ``加硬镀膜镜片检验日报表1102A组1机-1.jpg`` -> ``11.02``.
    Returns "" when the filename does not carry a recognisable date.
    """
    name = Path(str(image_path or "")).name
    m = _DATE_RE.search(name)
    if not m:
        return ""
    mm, dd = int(m.group(1)), int(m.group(2))
    if 1 <= mm <= 12 and 1 <= dd <= 31:
        return f"{mm:02d}.{dd:02d}"
    return ""


def _header_meta(con: sqlite3.Connection, batch_id: str, image_path: str) -> tuple[str, str]:
    """Return (recorder, date) for the table header when it is already known.

    The current evidence schema stores only body cells (the header lines
    ``班组/班次/记录人/日期`` are not ingested as review records), so the
    recorder is left blank unless a batch note carries explicit metadata.
    The date falls back to the source filename (``1127`` -> ``11.27``).
    """
    recorder = ""
    date = ""
    try:
        row = con.execute("SELECT note FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
        note = row["note"] if row is not None else None
        if note:
            meta = json.loads(note)
            if isinstance(meta, dict):
                recorder = str(meta.get("recorder") or meta.get("记录人") or "").strip()
                date = str(meta.get("date") or meta.get("日期") or "").strip()
    except (sqlite3.Error, TypeError, ValueError):
        pass
    if not date:
        date = date_from_image_path(image_path)
    return recorder, date


def _decision_source(row: sqlite3.Row) -> str:
    ctype = row["correction_type"] if "correction_type" in row.keys() else None
    if ctype == "adopt_candidate":
        return "adopt_candidate"
    try:
        latest = row["action"] if "action" in row.keys() else None
    except Exception:  # noqa: BLE001
        latest = None
    if latest == "adopt_candidate":
        return "adopt_candidate"
    return "manual"


class CorpusRecorder:
    """Crops cells and maintains runs/corpus/manifest.csv for one project root."""

    def __init__(
        self,
        project_root: Path,
        *,
        base_dir: Path | None = None,
        crop_rel_prefix: str = CORPUS_REL,
        grids=None,
    ):
        self.root = Path(project_root).resolve()
        self.base_dir = Path(base_dir).resolve() if base_dir is not None else (self.root / "runs" / "corpus")
        self.crop_rel_prefix = crop_rel_prefix.strip("/")
        self._grids = grids
        self._lock = threading.Lock()

    # -- grid helper -------------------------------------------------------
    def _get_grids(self):
        if self._grids is None:
            self._grids = _GridCache(self.root)
        return self._grids

    # -- manifest ----------------------------------------------------------
    def _manifest_path(self) -> Path:
        return self.base_dir / MANIFEST_NAME

    def _upsert_manifest(self, entry: dict) -> None:
        path = self._manifest_path()
        with _MANIFEST_LOCK:
            rows: list[dict] = []
            if path.is_file():
                try:
                    with path.open("r", encoding="utf-8", newline="") as fh:
                        for raw in csv.DictReader(fh):
                            rows.append({k: (raw.get(k) or "") for k in MANIFEST_FIELDS})
                except OSError:
                    rows = []
            replaced = False
            for i, row in enumerate(rows):
                if row.get("record_id") == entry["record_id"]:
                    rows[i] = {k: str(entry.get(k) or "") for k in MANIFEST_FIELDS}
                    replaced = True
                    break
            if not replaced:
                rows.append({k: str(entry.get(k) or "") for k in MANIFEST_FIELDS})
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix="manifest_", suffix=".csv", dir=str(path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                    writer = csv.DictWriter(fh, fieldnames=list(MANIFEST_FIELDS))
                    writer.writeheader()
                    for row in rows:
                        writer.writerow({k: row.get(k, "") for k in MANIFEST_FIELDS})
                os.replace(tmp_name, path)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise

    def manifest_rows(self) -> list[dict]:
        path = self._manifest_path()
        if not path.is_file():
            return []
        with path.open("r", encoding="utf-8", newline="") as fh:
            return [{k: (r.get(k) or "") for k in MANIFEST_FIELDS} for r in csv.DictReader(fh)]

    # -- record ------------------------------------------------------------
    def record(self, con: sqlite3.Connection, record_id: str) -> dict:
        """Write crops + manifest row for a decided record. Never raises."""
        warnings: list[dict] = []
        info = {
            "record_id": record_id,
            "recorded": False,
            "crop_path": None,
            "crop_2x_path": None,
            "manifest": str((self.crop_rel_prefix + "/" + MANIFEST_NAME)),
            "warnings": warnings,
        }
        try:
            row = con.execute(
                """SELECT r.*, i.kind AS image_kind
                   FROM review_records r JOIN images i ON i.image_id = r.image_id
                   WHERE r.record_id = ?""",
                (record_id,),
            ).fetchone()
            if row is None:
                warnings.append({"code": "CORPUS_RECORD_NOT_FOUND", "message": f"记录不存在：{record_id}"})
                return info
            batch_id = row["batch_id"]
            field_name = row["field_name"]
            image_path = row["image_path"]
            kind = row["image_kind"]
            grid_row = int(row["grid_row"])
            grid_col = int(row["grid_col"])
            truth = row["final_value"] if row["final_value"] is not None else ""
            recorder, date = _header_meta(con, batch_id, image_path)
            decision_source = _decision_source(row)
        except Exception as exc:  # noqa: BLE001
            warnings.append({"code": "CORPUS_DB_ERROR", "message": f"{type(exc).__name__}: {exc}"})
            return info

        # Validate path components before touching the filesystem.
        for label, value in (("batch_id", batch_id), ("record_id", record_id)):
            if not isinstance(value, str) or not _SAFE_NAME_RE.match(value):
                warnings.append({"code": "CORPUS_BAD_ID", "message": f"非法 {label}：{value!r}"})
                return info

        crop_rel = f"{self.crop_rel_prefix}/{batch_id}/{record_id}.jpg"
        try:
            valid, _ = resolve_under_root(self.root, crop_rel, "crop_path")
            if valid != crop_rel:
                raise ValueError("normalized path mismatch")
        except Exception as exc:  # noqa: BLE001
            warnings.append({"code": "CORPUS_BAD_PATH", "message": str(exc)})
            return info

        try:
            grids = self._get_grids()
            stored_bbox = None
            raw_bbox = row["bbox"] if "bbox" in row.keys() else None
            if raw_bbox:
                import json as _json
                try:
                    arr = _json.loads(raw_bbox) if isinstance(raw_bbox, str) else raw_bbox
                    if isinstance(arr, (list, tuple)) and len(arr) == 4:
                        stored_bbox = [int(v) for v in arr]
                except (TypeError, ValueError):
                    stored_bbox = None
            if stored_bbox is not None:
                img = grids._image(image_path)
                bbox, reason = stored_bbox, None
            else:
                # 生产路径禁止按 grid_row 推算网格兜底：无提取期真实 bbox 宁可跳过素材存盘
                img, bbox, reason = None, None, "BBOX_MISSING_OR_INVALID"
        except Exception as exc:  # noqa: BLE001
            img, bbox, reason = None, None, f"CORPUS_BBOX_ERROR:{type(exc).__name__}:{exc}"
        if reason is not None or bbox is None:
            warnings.append(
                {
                    "record_id": record_id,
                    "code": "CORPUS_BBOX_UNAVAILABLE",
                    "message": f"无法定位当前格，已跳过素材存盘：{reason}",
                }
            )
            return info

        x0, y0, x1, y1 = bbox
        try:
            crop = img[y0:y1, x0:x1]
            if crop is None or getattr(crop, "size", 0) == 0:
                raise ValueError("empty crop")
            cv2 = grids.mod().cv2
            ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 92])
            if not ok:
                raise ValueError("encode failed")
            # 规则（2026-12-28）：@2x 放大图不再对每次决策都生成——只有「数字格被边框线误识成
            # 1/L」时才由 /api/record/recheck 裁中心图再确认（内存里做，不落盘）。
            out_dir = self.base_dir / batch_id
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{record_id}.jpg").write_bytes(buf.tobytes())
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                {
                    "record_id": record_id,
                    "code": "CORPUS_WRITE_FAILED",
                    "message": f"素材裁图写入失败：{type(exc).__name__}: {exc}",
                }
            )
            return info

        entry = {
            "record_id": record_id,
            "batch": batch_id,
            "field": field_name,
            "truth": truth,
            "recorder": recorder,
            "date": date,
            "crop_path": crop_rel,
            "decision_source": decision_source,
        }
        try:
            self._upsert_manifest(entry)
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                {
                    "record_id": record_id,
                    "code": "CORPUS_MANIFEST_FAILED",
                    "message": f"manifest.csv 写入失败：{type(exc).__name__}: {exc}",
                }
            )
            info.update(
                {
                    "recorded": True,
                    "crop_path": crop_rel,
                    "bbox": list(bbox),
                    "truth": truth,
                    "decision_source": decision_source,
                }
            )
            return info

        info.update(
            {
                "recorded": True,
                "crop_path": crop_rel,
                "bbox": list(bbox),
                "field": field_name,
                "truth": truth,
                "recorder": recorder,
                "date": date,
                "decision_source": decision_source,
            }
        )
        return info


def record_decision(con, project_root: Path, record_id: str, **kwargs) -> dict:
    """Convenience wrapper: one-off CorpusRecorder for the default corpus dir."""
    return CorpusRecorder(project_root, **kwargs).record(con, record_id)
