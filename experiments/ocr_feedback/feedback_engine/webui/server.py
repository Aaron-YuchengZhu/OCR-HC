"""Stdlib-only local Web UI server for feedback_engine review queue.

Design:
- ``ThreadingHTTPServer`` bound to 127.0.0.1 only; no third-party dependency.
- Static single-page app in ``static/`` (HTML/CSS/JS, no CDN, no build step).
- All reads go through ``review.py`` helpers; all writes call
  ``review.decide`` inside the engine's own transaction (no direct SQLite
  writes from the UI layer).
- Cell bbox comes from the same ``vlm._GridCache`` grid/crop logic used by the
  VLM candidate flow (hard: lines_v2 + fix_lines; daily: daily_lines +
  detect_col_shift). Missing grid → bbox=None + warning, never blocks review.
- confirm / submit / keep-original decisions also trigger ``CorpusRecorder``
  (crop + 2x crop + manifest.csv); corpus failures only add warnings.
"""

from __future__ import annotations

import argparse
import base64
import csv
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .. import accuracy as accuracy_mod
from .. import review as review_mod
from ..corpus import CorpusRecorder
from ..db import SCHEMA_VERSION, db_error, db_path_for, initialize, open_db, schema_version_of
from ..errors import FeedbackError, error_envelope, ok_envelope
from ..paths import ROOT_MARKER, resolve_project_root, resolve_store_root, resolve_under_root
from ..vlm import _GridCache
from .. import dict_csv
from .. import whole_table
from .. import recognition_rules, delivery, ontology
from .. import train_jobs
from .. import ocr_test

STATIC_DIR = Path(__file__).with_name("static")
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_BODY = 1_000_000
UPLOAD_BODY_MAX = 128_000_000  # base64 图片上传（约 96MB 原图）
UPLOAD_CATEGORIES = {
    "hard": "加硬生产记录表",
    "daily": "加硬镀膜镜片检验日报表",
}
_SAFE_NAME_RE = re.compile(r"[^\w.\-\u4e00-\u9fff]+", re.UNICODE)
FLAG_PRIORITY = ("NUM_UNPARSEABLE", "OCR_VOTE_DISAGREE", "OCR_LOW_CONFIDENCE")
_STATIC_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
}

# One process, single local user: serialize writes + corpus manifest updates.
_WRITE_LOCK = threading.Lock()

# 上传任务注册表（内存态，重启即清；任务幂等靠 evidence sha 去重）
_UPLOAD_JOBS: dict[str, dict] = {}
_UPLOAD_JOBS_LOCK = threading.Lock()

# 分块上传会话：每个文件单独一个小请求，避免单次 128MB JSON 长时间占用连接
_UPLOAD_SESSIONS: dict[str, dict] = {}
_UPLOAD_SESSIONS_LOCK = threading.Lock()
_SESSION_FILE_B64_MAX = 48_000_000      # 单文件 base64 上限（约 36MB 原图）
_SESSION_TOTAL_B64_MAX = 240_000_000    # 单会话累计 base64 上限
_SESSION_TTL_SECONDS = 2 * 3600


class _UploadCancelled(Exception):
    """用户取消上传任务时在工作线程内抛出。"""


class _UploadControl:
    """上传任务的打断/继续/取消控制点（逐文件、逐张图生效）。"""

    def __init__(self):
        self._cond = threading.Condition()
        self.paused = False
        self.cancelled = False

    def pause(self) -> bool:
        with self._cond:
            if self.cancelled:
                return False
            self.paused = True
            return True

    def resume(self) -> bool:
        with self._cond:
            if self.cancelled:
                return False
            self.paused = False
            self._cond.notify_all()
            return True

    def cancel(self) -> None:
        with self._cond:
            self.cancelled = True
            self.paused = False
            self._cond.notify_all()

    def checkpoint(self, on_pause=None) -> None:
        with self._cond:
            while self.paused and not self.cancelled:
                if on_pause:
                    on_pause()
                self._cond.wait(timeout=0.5)
            if self.cancelled:
                raise _UploadCancelled("用户取消上传")

# 模型导出任务注册表（异步 + 进度百分比）
_EXPORT_JOBS: dict[str, dict] = {}
_EXPORT_JOBS_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# store helpers (same pattern as feedback_engine.cli)
# ---------------------------------------------------------------------------
def _open_read(store: Path) -> sqlite3.Connection:
    dbp = db_path_for(store)
    if not dbp.is_file():
        raise FeedbackError(
            "DB_ERROR", f"存储尚未初始化（缺少 {dbp}），请先运行 feedback init", {"db": str(dbp)}
        )
    con = open_db(store)
    version = schema_version_of(con)
    if version is None:
        con.close()
        raise FeedbackError("DB_ERROR", f"存储结构不完整（缺少 schema_meta）：{dbp}", {"db": str(dbp)})
    if version != SCHEMA_VERSION:
        con.close()
        raise FeedbackError(
            "SCHEMA_VERSION_MISMATCH",
            f"数据库 schema_version={version} 与引擎版本 {SCHEMA_VERSION} 不兼容",
            {"found": version, "expected": SCHEMA_VERSION, "db": str(dbp)},
        )
    return con


def _open_write(store: Path) -> sqlite3.Connection:
    con = open_db(store)
    try:
        initialize(con)
    except BaseException:
        con.close()
        raise
    return con


# ---------------------------------------------------------------------------
# geometry (bbox overlay + crop) — lazy, cached per image/cell
# ---------------------------------------------------------------------------
def _parse_bbox(raw) -> list[int] | None:
    """解析 review_records.bbox（JSON 或 4 元素数组），失败返回 None。"""
    if raw is None:
        return None
    try:
        arr = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(arr, (list, tuple)) or len(arr) != 4:
            return None
        nums = [int(round(float(v))) for v in arr]
        if nums[2] <= nums[0] or nums[3] <= nums[1]:
            return None
        return nums
    except (TypeError, ValueError):
        return None


def _order_wide_bbox(bbox, width_limit: int | None = None) -> list[int]:
    """订单编号扁长框：标准格向右多读约一列（覆盖右侧镜片种类区域），以读到完整长订单名。

    不改变落库 bbox（仍是真实格线），只用于裁图重检 / VLM 判读；列结构保持独立。
    """
    x0, y0, x1, y1 = [int(v) for v in bbox]
    pad = min(320, max(120, int(round((x1 - x0) * 1.0))))
    x1 = min(width_limit, x1 + pad) if width_limit is not None else x1 + pad
    return [x0, y0, x1, y1]


class GeometryProvider:
    """Resolve grid bboxes for records; heavy OCR imports stay lazy."""

    def __init__(self, project_root: Path, grids=None, allow_grid_fallback: bool | None = None):
        self.root = Path(project_root).resolve()
        self._grids = grids
        # 显式注入 grids（单测/fixture）才允许网格推算；生产一律以 review_records.bbox 为唯一权威
        self.allow_grid_fallback = (grids is not None) if allow_grid_fallback is None else allow_grid_fallback
        self._cache: dict[tuple, dict] = {}
        self._lock = threading.Lock()

    def _get_grids(self):
        if self._grids is None:
            self._grids = _GridCache(self.root)
        return self._grids

    def lookup(self, image_path: str, kind: str, grid_row: int, grid_col: int, bbox_json=None) -> dict:
        # 唯一权威：提取期真实格坐标（recognize.py 跳行后 grid_row 与网格带号会错位）
        bbox = _parse_bbox(bbox_json)
        if bbox is not None:
            return {"bbox": bbox, "bbox_error": None, "bbox_source": "recorded"}
        if not self.allow_grid_fallback:
            # 生产路径绝不静默按 grid_row 反推坐标：宁可显式无裁图并报错
            return {"bbox": None, "bbox_error": "BBOX_MISSING_OR_INVALID", "bbox_source": "none"}
        key = (image_path, kind, int(grid_row), int(grid_col))
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                return dict(cached)
            try:
                grids = self._get_grids()
                _img, bbox, reason = grids.locate(image_path, kind, int(grid_row), int(grid_col))
            except Exception as exc:  # noqa: BLE001 - never block review on bbox failure
                bbox, reason = None, f"BBOX_ERROR:{type(exc).__name__}:{exc}"
            result = {
                "bbox": list(bbox) if bbox else None,
                "bbox_error": reason,
                "bbox_source": "grid_fallback" if bbox else "none",
            }
            self._cache[key] = result
            return dict(result)

    def clear(self):
        with self._lock:
            self._cache.clear()


# ---------------------------------------------------------------------------
# data builders
# ---------------------------------------------------------------------------
def _parse_json(text, default):
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _flag_codes(flags) -> set[str]:
    codes = set()
    if isinstance(flags, list):
        for f in flags:
            if isinstance(f, dict) and f.get("code"):
                codes.add(str(f["code"]))
    return codes


def _flag_rank(flags) -> int:
    codes = _flag_codes(flags)
    for i, code in enumerate(FLAG_PRIORITY):
        if code in codes:
            return i
    return len(FLAG_PRIORITY)


# 镀膜检验日报表真正印出的两个关键列：镀膜工号 / 炉号。
# 不含「完成检验工号」（本表无此列，旧口径把它恒算作空 → 任意一格空就误判统计行）；
# 且两格必须「都在表里且都为空」才算统计行（缺格可能是已核对/已标 NA，不算空）。
STATS_KEY_FIELDS = ("镀膜工号", "炉号")
# '_'：入库空格的 raw 标记（OCR 对空白格输出 '_'），不算空会让统计行判定永远失配
_EMPTY_STATS_VALUES = {"", "_", "na", "null", "none", "-", "--", "—", "－", "/", "//", "\\", "／", "＼", "空"}


def _is_stats_empty(value) -> bool:
    return str(value if value is not None else "").strip().lower() in _EMPTY_STATS_VALUES


_STATS_CORE_NUM_FIELDS = ("检验数量", "A", "B", "C", "返工", "报废", "加硬合格", "加硬报废", "留片")
_STATS_NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")


def _has_core_numeric_data(group: list[dict]) -> bool:
    """真实数据行即使镀膜工号/炉号漏读，检验数量/A 等核心数字格仍会有值。"""
    for it in group:
        if it["field_name"] not in _STATS_CORE_NUM_FIELDS:
            continue
        for key in ("final_value", "raw_ocr"):
            v = str(it.get(key) or "").strip()
            if _STATS_NUM_RE.fullmatch(v):
                return True
    return False


def _all_rows_for_stats(con: sqlite3.Connection, batch_id: str) -> list[dict]:
    """整批全部记录（含已决策/已标 NA），作为统计行判定的完整行上下文。

    只拿筛选后的 pending 列表判定会把「已核对/已标 NA 的关键格」误当成缺格/空格，
    从而把整行真实数据误判为统计行（2026-12-31 1142 行全隐藏事故根因）。
    """
    return [dict(r) for r in con.execute(
        "SELECT image_path, grid_row, field_name, raw_ocr, final_value, review_status "
        "FROM review_records WHERE batch_id=?",
        (batch_id,),
    ).fetchall()]


def _mark_stats_rows(items: list[dict], all_rows: list[dict] | None = None) -> None:
    """标记镀膜表统计行：两列关键字段都在且都为空，且核心数字格全无有效数字。"""
    ctx = all_rows if all_rows is not None else items
    # 整批出现过镀膜工号或炉号才启用（加硬表无这些字段，不受影响）
    if not any(it["field_name"] in ("镀膜工号", "炉号") for it in ctx):
        return
    by_row: dict[tuple, list[dict]] = {}
    for it in ctx:
        by_row.setdefault((it["image_path"], it["grid_row"]), []).append(it)
    stats_keys: set[tuple] = set()
    for key, group in by_row.items():
        if _has_core_numeric_data(group):
            continue
        by_field = {it["field_name"]: it for it in group}
        if not all(fname in by_field for fname in STATS_KEY_FIELDS):
            continue  # 缺关键列：依据不足，不判统计行
        if all(_is_stats_empty(by_field[fname]["raw_ocr"])
               and _is_stats_empty(by_field[fname]["final_value"])
               for fname in STATS_KEY_FIELDS):
            stats_keys.add(key)
    for it in items:
        if (it["image_path"], it["grid_row"]) in stats_keys:
            it["stats_row"] = True
            it["stats_reason"] = "关键字段两格为空且核心数字格无有效数值，判为统计行（默认不识别）"


_ALNUM_FIELD_RE = re.compile(r"^[A-Za-z0-9]+$")
_FURNACE_RULE_MSG = "炉号可为 1~20 的数字，最多 4 个，用「、」分隔，或填「无」"

# 直径符号变体：希腊字母 φ/Φ/ϕ、直径符号 ⌀、空集 ∅、ø/Ø、￠。
# 手写直径有的写希腊字母有的写斜杠圈，OCR 各读各的；统一归一成 Ø（记成直径）。
_DIAMETER_SYMBOL_RE = re.compile(r"[φΦϕ⌀∅øØ￠]")
_DIAMETER_FIELDS = ("订单编号", "镜片种类")


def _norm_diameter_symbol(field_name, value):
    """订单编号/镜片种类里的直径符号变体统一成 Ø；其余字段原样返回。"""
    v = str(value if value is not None else "")
    if field_name in _DIAMETER_FIELDS and _DIAMETER_SYMBOL_RE.search(v):
        return _DIAMETER_SYMBOL_RE.sub("Ø", v)
    return value


def _norm_furnace_value(field_name, value):
    """炉号分隔符统一成「、」；不合规的值原样返回（交由严格校验拦截）。"""
    if field_name != "炉号" or value is None:
        return value
    canon = recognition_rules.parse_furnace_value(value)
    return canon if canon is not None else value


def _validate_field_value(con, field_name: str, field_type: str, value) -> str | None:
    """字段级字符约束（严格模式）：返回错误文案或 None。空值等价对所有字段合法。"""
    v = str(value if value is not None else "").strip()
    if v.lower() in _EMPTY_STATS_VALUES:
        return None
    if field_name in ("镀膜工号", "完成检验工号"):
        return None if _ALNUM_FIELD_RE.fullmatch(v) else f"{field_name} 只能是字母和数字：{v!r}"
    if field_name == "炉号":
        return None if recognition_rules.parse_furnace_value(v) is not None else f"{_FURNACE_RULE_MSG}：{v!r}"
    if field_type == "number":
        # 与识别设置共用同一套列级语法：整数或 x.5，'-' 表示空值
        return recognition_rules.validate_column_value(field_name, field_type, v)
    if field_name == "订单编号":
        # 按原单照填：cf / kc 等缩写直接写字面值，不做中文全称映射；
        # 直径符号变体（φ/⌀/∅/ø/￠ 等）先归一成 Ø 再校验
        v = _norm_diameter_symbol(field_name, v)
        if not re.fullmatch(r"[A-Za-z0-9\u4e00-\u9fffØ][A-Za-z0-9\u4e00-\u9fffØ._\-/()*+ ]*", v):
            return f"订单编号只能是缩写/全称标识符：{v!r}"
        return None
    if field_name == "加工要求":
        return recognition_rules.validate_column_value(field_name, field_type, v)
    return None


def _source_table(images: list[dict]) -> str:
    if not images:
        return ""
    if len(images) == 1:
        return Path(images[0]["rel_path"]).name
    return ", ".join(Path(i["rel_path"]).name for i in images)


def _source_format(root: Path | None, source_dir: str, images: list[dict]) -> str:
    """还原上传原格式：PDF 在落盘时已渲染成 .jpg，靠 sidecar 记录真实来源。"""
    if root is not None and source_dir:
        src = Path(str(source_dir).replace("\\", "/"))
        if len(src.parts) >= 3 and src.parts[0] == "runs" and src.parts[1] == "webui_uploads":
            marker = root / src.parts[0] / src.parts[1] / src.parts[2] / "upload_formats.json"
            if marker.is_file():
                try:
                    fmts = json.loads(marker.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    fmts = {}
                if isinstance(fmts, dict) and fmts:
                    found = set()
                    for img in images:
                        f = fmts.get(str(img.get("rel_path") or "").replace("\\", "/"))
                        if f in ("jpg", "pdf"):
                            found.add(f)
                    if len(found) == 1:
                        return next(iter(found))
                    if len(found) > 1:
                        return "mixed"
    return "jpg"


def _require_active_batch(con: sqlite3.Connection, batch_id: str) -> sqlite3.Row:
    row = con.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
    if row is None or row["deleted_at"]:
        raise FeedbackError("BATCH_NOT_FOUND", f"批次不存在或已删除：{batch_id}", {"batch_id": batch_id})
    return row


def list_batches(con: sqlite3.Connection, root: Path | None = None) -> dict:
    batches = []
    for b in con.execute(
        "SELECT * FROM batches WHERE deleted_at IS NULL ORDER BY created_at, batch_id"
    ).fetchall():
        batch_id = b["batch_id"]
        summary = review_mod.get_summary(con, batch_id)
        images = [
            {
                "image_id": i["image_id"],
                "rel_path": i["rel_path"],
                "kind": i["kind"],
                "width": i["width"],
                "height": i["height"],
            }
            for i in con.execute(
                "SELECT image_id, rel_path, kind, width, height FROM images WHERE batch_id = ? ORDER BY rel_path",
                (batch_id,),
            ).fetchall()
        ]
        candidate_count = 0
        pending_candidate_count = 0
        for r in con.execute(
            "SELECT suggested_candidates, review_status FROM review_records WHERE batch_id = ?", (batch_id,)
        ).fetchall():
            cands = _parse_json(r["suggested_candidates"], [])
            if isinstance(cands, list) and cands:
                candidate_count += 1
                if r["review_status"] == "pending":
                    pending_candidate_count += 1
        batches.append(
            {
                "batch_id": batch_id,
                "source_dir": b["source_dir"],
                "output_dir": b["output_dir"],
                "ocr_engine": b["ocr_engine"],
                "created_at": b["created_at"],
                "note": b["note"],
                "source_table": _source_table(images),
                "source_format": _source_format(root, b["source_dir"], images),
                "images": images,
                "total": summary["total"],
                "pending": summary["pending"],
                "deferred": summary.get("deferred", 0),
                "pending_work": summary.get("pending_work", summary["pending"]),
                "confirmed": summary["confirmed"],
                "corrected": summary["corrected"],
                "keep_original": summary["keep_original"],
                "rejected": summary["rejected"],
                "cancelled": summary["cancelled"],
                "decided": summary["decided"],
                "skipped_events": summary["skipped_events"],
                "candidate_count": candidate_count,
                "pending_candidate_count": pending_candidate_count,
            }
        )
    return {"batches": batches, "count": len(batches), "local_only": True}


def _image_url(batch_id: str, image_path: str) -> str:
    return f"/api/batch/{quote(batch_id, safe='')}/image?path={quote(image_path, safe='')}"


def _deferred_record_ids(con: sqlite3.Connection, batch_id: str) -> set:
    """本批次中处于「暂存待定」的记录 id 集合。"""
    rows = con.execute(
        f"""SELECT r.record_id FROM review_records r
            WHERE r.batch_id = ? AND r.review_status = 'pending'
              AND {review_mod._DEFERRED_PREDICATE}""",
        (batch_id,),
    ).fetchall()
    return {r["record_id"] for r in rows}


def list_batch_records(
    con: sqlite3.Connection,
    project_root: Path,
    batch_id: str,
    geometry: GeometryProvider,
    *,
    status: str = "pending",
    order: str = "table",
    flagged: bool | None = None,
    hide_stats: bool = False,
) -> dict:
    if order not in ("priority", "table"):
        raise FeedbackError("VALIDATION_ERROR", "order 必须是 priority 或 table", {"path": "order", "got": order})
    raw = review_mod.list_records(
        con, project_root, batch_id, status=status, limit=review_mod.MAX_LIMIT, offset=0, verify_image=False
    )
    kinds = {
        r["rel_path"]: r["kind"]
        for r in con.execute("SELECT rel_path, kind FROM images WHERE batch_id = ?", (batch_id,)).fetchall()
    }
    # 用户⚑标记（表可能尚未创建：读连接不跑 initialize，缺表按无标记处理）
    user_flagged: dict[str, int] = {}
    try:
        for r in con.execute(
            "SELECT record_id, flagged FROM user_flags WHERE flagged = 1"
        ).fetchall():
            user_flagged[r["record_id"]] = 1
    except sqlite3.OperationalError:
        user_flagged = {}
    items = []
    deferred_ids = _deferred_record_ids(con, batch_id)
    label_dirs = delivery.label_dir_map(con)
    for it in raw["items"]:
        kind = kinds.get(it["image_path"], "unknown")
        geom = geometry.lookup(it["image_path"], kind, it["grid_row"], it["grid_col"], it.get("bbox"))
        image_info = it.get("image") or {}
        truth_val = it["final_value"] if it["final_value"] is not None else ""
        labeled_rel = ""
        if it["review_status"] in ("confirmed", "corrected", "keep_original") and str(truth_val).strip():
            _dirname = label_dirs.get(str(truth_val).strip()) or delivery.safe_dirname(str(truth_val))
            _lp = project_root / delivery.LABELED_REL / _dirname / f"{it['record_id']}.jpg"
            try:
                if _lp.is_file():
                    labeled_rel = _lp.relative_to(project_root).as_posix()
            except (OSError, ValueError):
                labeled_rel = ""
        items.append(
            {
                "record_id": it["record_id"],
                "batch_id": it["batch_id"],
                "image_path": it["image_path"],
                "image_kind": kind,
                "grid_row": it["grid_row"],
                "grid_col": it["grid_col"],
                "field_name": it["field_name"],
                "field_type": it["field_type"],
                "raw_ocr": it["raw_ocr"],
                "original_value": it["original_value"],
                "rule_value": it["rule_value"],
                "final_value": it["final_value"],
                "human_corrected_value": it["human_corrected_value"],
                "confidence": it["confidence"],
                "agree": it["agree"],
                "views_source": it["views_source"],
                "business_rule_flags": it["business_rule_flags"],
                "suggested_candidates": it["suggested_candidates"],
                "review_status": it["review_status"],
                "deferred": it["record_id"] in deferred_ids,
                "correction_type": it["correction_type"],
                "reviewer": it["reviewer"],
                "reviewed_at": it["reviewed_at"],
                "decision_seq": it["decision_seq"],
                "user_flagged": bool(user_flagged.get(it["record_id"])),
                "image_url": _image_url(batch_id, it["image_path"]),
                "image_width": image_info.get("width") or _image_table_width(con, batch_id, it["image_path"]),
                "image_height": image_info.get("height") or _image_table_height(con, batch_id, it["image_path"]),
                "bbox": geom["bbox"],
                "bbox_error": geom["bbox_error"],
                "bbox_source": geom.get("bbox_source", "none"),
                "stats_row": False,
                "stats_reason": None,
                "column_rule_error": recognition_rules.validate_column_value(
                    it["field_name"], it["field_type"], it["final_value"]
                ),
                "outside_scope": "outside_recognition_scope" in (it["business_rule_flags"] or "[]"),
                # 已重命名归档（runs/labeled/<复核值>/<record_id>.jpg 存在）
                "labeled": bool(labeled_rel),
                "labeled_path": labeled_rel,
            }
        )
    # 镀膜检验日报表统计行：镀膜工号 / 炉号 两格都在且都为空，且核心数字格无有效数值
    # 用整批全部记录做行上下文，避免已核对/已标 NA 的关键格被误当作空格
    _mark_stats_rows(items, all_rows=_all_rows_for_stats(con, batch_id))
    stats_hidden = sum(1 for it in items if it["stats_row"]) if hide_stats else 0
    if hide_stats:
        items = [it for it in items if not it["stats_row"]]
    if flagged is True:
        items = [it for it in items if it["user_flagged"]]
    if order == "priority":
        # Python's sort is stable: equal (flag rank, confidence) keep table order.
        items.sort(
            key=lambda it: (
                _flag_rank(it["business_rule_flags"]),
                it["confidence"] if it["confidence"] is not None else 1.0,
            )
        )
    return {
        "batch_id": batch_id,
        "status_filter": raw["status_filter"],
        "counts": raw["counts"],
        "total": raw["total"],
        "returned": len(items),
        "order": order,
        "stats_hidden": stats_hidden,
        "items": items,
        "warnings": raw["warnings"],
    }


def _image_table_width(con, batch_id, rel_path):
    row = con.execute(
        "SELECT width FROM images WHERE batch_id = ? AND rel_path = ?", (batch_id, rel_path)
    ).fetchone()
    return row["width"] if row else None


def _image_table_height(con, batch_id, rel_path):
    row = con.execute(
        "SELECT height FROM images WHERE batch_id = ? AND rel_path = ?", (batch_id, rel_path)
    ).fetchone()
    return row["height"] if row else None


def _count_stats_hidden_pending(con: sqlite3.Connection, batch_id: str) -> int:
    """统计行隐藏的 pending 格数：与 records 接口 hide_stats=1 的隐藏口径一致。"""
    rows = con.execute(
        "SELECT image_path, grid_row, field_name, raw_ocr, final_value "
        "FROM review_records WHERE batch_id=? AND review_status='pending'",
        (batch_id,),
    ).fetchall()
    items = [dict(r) for r in rows]
    _mark_stats_rows(items, all_rows=_all_rows_for_stats(con, batch_id))
    return sum(1 for it in items if it.get("stats_row"))


def batch_summary(con: sqlite3.Connection, batch_id: str) -> dict:
    data = review_mod.get_summary(con, batch_id)
    # 待核对 = 未决策且未暂存；暂存格不阻塞导出（但会写进导出 CSV 的「暂存待定」行）
    pending_work = int(data.get("pending_work", data.get("pending", 0)))
    deferred = int(data.get("deferred", 0))
    # 统计行隐藏格也是 pending，但默认不进核对工作区 → 从待核对里扣除，
    # 与 hide_stats=1 的列表条数保持同一口径（否则头部 3194 / 列表 967 对不上）
    stats_pending = _count_stats_hidden_pending(con, batch_id)
    data["stats_pending"] = stats_pending
    pending_work = max(0, pending_work - stats_pending)
    data["pending_work"] = pending_work
    data["golden_export_ready"] = pending_work == 0 and data["total"] > 0
    data["golden_export_enabled"] = False  # TODO(golden): export
    data["golden_note"] = "本表核对完成，可导出人工金标（TODO(golden): export）" if data["golden_export_ready"] else None
    if data["golden_export_ready"] and deferred:
        data["golden_note"] = f"本表核对完成（另有 {deferred} 格暂存待定，已在导出 CSV 中标注）"
    return data


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------
class FeedbackWebHandler(BaseHTTPRequestHandler):
    server_version = "OCRHC-FeedbackWebUI/1.0"

    # -- low-level send helpers -------------------------------------------
    def log_message(self, fmt, *args):  # noqa: A003 - keep console tidy
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status: int, body: bytes, content_type: str, extra_headers: dict | None = None):
        headers = {"Cache-Control": "no-store"}
        headers.update(extra_headers or {})
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _send_error(self, err: FeedbackError):
        status = {2: 400, 3: 404, 4: 409, 5: 409, 1: 500}.get(err.exit_code, 500)
        self._send_json(status, error_envelope(err))

    def _ok(self, data: dict, *, idempotent=None, warnings=None, status: int = 200):
        self._send_json(status, ok_envelope(data, idempotent=idempotent, warnings=warnings))

    def _store(self) -> Path:
        return self.server.store

    def _root(self) -> Path:
        return self.server.root

    def _geometry(self) -> GeometryProvider:
        return self.server.geometry

    # -- GET ---------------------------------------------------------------
    def do_GET(self):  # noqa: N802
        parsed = urlsplit(self.path)
        parts = [unquote(p) for p in parsed.path.split("/") if p]
        query = parse_qs(parsed.query)
        try:
            if parsed.path == "/favicon.ico":
                self.send_response(204)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not parts or parts == ["index.html"]:
                return self._serve_static("index.html")
            if parts[0] == "static" and len(parts) == 2:
                return self._serve_static(parts[1])
            if parts == ["api", "settings", "recognition"]:
                con = _open_read(self._store())
                try:
                    rules = recognition_rules.get_rules(con)
                    return self._ok({"rules": rules})
                finally:
                    con.close()
            if parts == ["api", "ontology"]:
                field = (query.get("field") or [None])[0]
                con = _open_read(self._store())
                try:
                    return self._ok(ontology.groups(con, self._root(), field_name=field))
                finally:
                    con.close()
            if parts == ["api", "training", "summary"]:
                con = _open_read(self._store())
                try:
                    return self._ok({
                        "labeled_dir": delivery.LABELED_REL.as_posix(),
                        "delivery_dir": delivery.DELIVERY_REL.as_posix(),
                        "training_dir": delivery.TRAINING_REL.as_posix(),
                        "rec_gt": (delivery.TRAINING_REL / "rec_gt.txt").as_posix(),
                        "decided": con.execute(
                            "SELECT COUNT(*) FROM review_records WHERE review_status IN ('confirmed','corrected','keep_original')"
                        ).fetchone()[0],
                    })
                finally:
                    con.close()
            if parts == ["api", "dataset", "summary"]:
                # 当前可用训练数据体量：rec_gt 样本数 + 字段数（已删除批次不计入）
                con = _open_read(self._store())
                try:
                    ov = train_jobs.dataset_overview(con, self._root())
                finally:
                    con.close()
                return self._ok({"samples": ov["samples"], "fields": ov["fields"],
                                 "deleted_excluded": ov["deleted_excluded"], "rec_gt": ov["rec_gt"]})
            if parts == ["api", "train", "overview"]:
                con = _open_read(self._store())
                try:
                    ov = train_jobs.dataset_overview(con, self._root())
                finally:
                    con.close()
                return self._ok(ov)
            if parts == ["api", "train", "recommend"]:
                con = _open_read(self._store())
                try:
                    rec = train_jobs.recommend_train(self._root(), con)
                finally:
                    con.close()
                return self._ok(rec)
            if parts == ["api", "train", "jobs"]:
                return self._ok({"jobs": train_jobs.list_jobs(self._root())})
            if len(parts) == 4 and parts[:3] == ["api", "train", "jobs"]:
                job = train_jobs.get_job(self._root(), parts[3])
                if job is None:
                    raise FeedbackError("JOB_NOT_FOUND", f"训练任务不存在：{parts[3]}", {"job_id": parts[3]})
                return self._ok(job)
            if len(parts) == 4 and parts[:3] == ["api", "train", "export-jobs"]:
                with _EXPORT_JOBS_LOCK:
                    ejob = dict(_EXPORT_JOBS.get(parts[3]) or {})
                if not ejob:
                    raise FeedbackError("JOB_NOT_FOUND", f"导出任务不存在：{parts[3]}", {"job_id": parts[3]})
                return self._ok(ejob)
            if parts == ["api", "train", "models"]:
                models = train_jobs.list_models(self._root())
                for m in models:
                    m["ready"] = ocr_test._model_weights_ready(self._root() / "runs" / "models" / str(m.get("id") or "") / "inference")
                return self._ok({"models": models})
            if parts == ["api", "ocr", "models"]:
                return self._ok({"models": ocr_test.list_models(self._root())})
            if len(parts) == 4 and parts[:3] == ["api", "ocr", "test"]:
                job = ocr_test.get_job(parts[3])
                if job is None:
                    raise FeedbackError("JOB_NOT_FOUND", f"识别任务不存在：{parts[3]}", {"job_id": parts[3]})
                payload = {k: v for k, v in job.items() if k not in ("thread",)}
                return self._ok(payload)
            if parts == ["api", "batches"]:
                con = _open_read(self._store())
                try:
                    return self._ok(list_batches(con, self._root()))
                finally:
                    con.close()
            if parts == ["api", "dict", "candidates"]:
                status = (query.get("status") or [None])[0]
                bucket = (query.get("bucket") or [None])[0]
                field = (query.get("field") or [None])[0]
                q = (query.get("q") or [None])[0]
                con = _open_read(self._store())
                try:
                    return self._ok(dict_csv.list_dict_candidates(
                        con, status=status or None, bucket=bucket or None, field=field or None, q=q or None,
                    ))
                finally:
                    con.close()
            if parts == ["api", "dict", "suggest"]:
                raw = (query.get("raw") or [""])[0]
                field = (query.get("field") or [None])[0]
                limit_raw = (query.get("limit") or ["5"])[0]
                try:
                    limit = max(1, min(10, int(limit_raw)))
                except ValueError:
                    limit = 5
                con = _open_read(self._store())
                try:
                    return self._ok({"items": dict_csv.suggest_from_dict(con, raw, field, limit=limit)})
                finally:
                    con.close()
            if parts == ["api", "dict", "values"]:
                con = _open_read(self._store())
                try:
                    return self._ok({"values": dict_csv.dict_truth_values(con)})
                finally:
                    con.close()
            if parts == ["api", "memory", "stats"]:
                from .. import memory as memory_mod

                con = _open_read(self._store())
                try:
                    data = memory_mod.stats(con, self._root())
                    data["blocked"] = con.execute("SELECT COUNT(*) FROM memory_blocklist").fetchone()[0]
                    return self._ok(data)
                finally:
                    con.close()
            if parts == ["api", "metrics", "accuracy"]:
                batch_id = (query.get("batch_id") or [None])[0]
                con = _open_read(self._store())
                try:
                    if batch_id:
                        _require_active_batch(con, batch_id)
                    return self._ok(accuracy_mod.accuracy_stats(con, self._root(), batch_id=batch_id))
                finally:
                    con.close()
            if len(parts) == 3 and parts[:2] == ["api", "upload"]:
                job_id = parts[2]
                with _UPLOAD_JOBS_LOCK:
                    job = _UPLOAD_JOBS.get(job_id)
                    if job is None:
                        raise FeedbackError("JOB_NOT_FOUND", f"上传任务不存在：{job_id}", {"job_id": job_id})
                    ctrl = job.get("control")
                    return self._ok({
                        **{k: v for k, v in job.items() if k not in ("thread", "control")},
                        "paused": bool(ctrl.paused) if ctrl else False,
                    })
            if len(parts) == 4 and parts[:3] == ["api", "dict", "candidate"]:
                cid = parts[3]
                con = _open_read(self._store())
                try:
                    return self._ok(dict_csv.get_dict_candidate(con, cid))
                finally:
                    con.close()
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "batch":
                batch_id = parts[2]
                leaf = parts[3]
                if leaf == "export.csv":
                    con = _open_read(self._store())
                    try:
                        _require_active_batch(con, batch_id)
                    finally:
                        con.close()
                    return self._serve_batch_export(batch_id)
                if leaf == "summary":
                    con = _open_read(self._store())
                    try:
                        _require_active_batch(con, batch_id)
                        return self._ok(batch_summary(con, batch_id))
                    finally:
                        con.close()
                if leaf == "records":
                    con = _open_read(self._store())
                    try:
                        _require_active_batch(con, batch_id)
                    finally:
                        con.close()
                    status = (query.get("status") or ["pending"])[0]
                    order = (query.get("order") or ["table"])[0]
                    flagged_raw = (query.get("flagged") or [""])[0]
                    flagged = {"1": True, "true": True, "0": False, "false": False}.get(
                        flagged_raw.lower(), None
                    )
                    con = _open_read(self._store())
                    try:
                        hide_stats = (query.get("hide_stats") or ["0"])[0].lower() in ("1", "true", "yes")
                        data = list_batch_records(
                            con, self._root(), batch_id, self._geometry(), status=status, order=order,
                            flagged=flagged, hide_stats=hide_stats,
                        )
                    finally:
                        con.close()
                    return self._ok(data, warnings=data.get("warnings") or None)
                if leaf == "image":
                    return self._serve_image(batch_id, (query.get("path") or [""])[0])
            raise FeedbackError("USAGE", f"未知接口：{parsed.path}", {"path": parsed.path})
        except FeedbackError as err:
            return self._send_error(err)
        except sqlite3.Error as exc:
            return self._send_error(db_error(exc, "数据库错误"))
        except Exception as exc:  # noqa: BLE001
            return self._send_error(FeedbackError("INTERNAL", f"未预期错误：{type(exc).__name__}: {exc}", {}))

    def _serve_batch_export(self, batch_id: str):
        """Download reviewed batch records as an Excel-friendly UTF-8 CSV."""
        con = _open_read(self._store())
        try:
            _require_active_batch(con, batch_id)
            rows = con.execute(
                """SELECT image_path, grid_row, grid_col, field_name, raw_ocr,
                          original_value, final_value, review_status, reviewer, reviewed_at
                   FROM review_records
                   WHERE batch_id = ? AND review_status IN
                         ('confirmed','corrected','keep_original','rejected','cancelled')
                   ORDER BY image_path, grid_row, grid_col, field_name""",
                (batch_id,),
            ).fetchall()
            # 暂存待定的记录也一并导出，状态列写明「暂存待定」——不静默丢格
            deferred_rows = con.execute(
                f"""SELECT image_path, grid_row, grid_col, field_name, raw_ocr,
                           original_value, final_value, review_status, reviewer, reviewed_at
                    FROM review_records r
                    WHERE r.batch_id = ? AND r.review_status = 'pending'
                      AND {review_mod._DEFERRED_PREDICATE}
                    ORDER BY image_path, grid_row, grid_col, field_name""",
                (batch_id,),
            ).fetchall()
        finally:
            con.close()
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(("图片", "行", "列", "字段", "OCR原始值", "识别值", "人工确认值", "状态", "复核人", "复核时间"))
        for row in rows:
            writer.writerow(tuple(row))
        for row in deferred_rows:
            writer.writerow((*tuple(row)[:7], "暂存待定", *tuple(row)[8:]))
        body = ("\ufeff" + output.getvalue()).encode("utf-8")
        filename = f"ocr_hc_{batch_id}_reviewed.csv"
        encoded = quote(filename)
        self._send(
            200,
            body,
            "text/csv; charset=utf-8",
            {"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
        )

    def do_HEAD(self):  # noqa: N802
        """Support browser and health-check HEAD probes without response bodies."""
        parsed = urlsplit(self.path)
        if parsed.path in ("/", "/index.html", "/static/app.js", "/static/style.css"):
            name = "index.html" if parsed.path in ("/", "/index.html") else parsed.path.rsplit("/", 1)[-1]
            path = STATIC_DIR / name
            if path.is_file():
                body = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", _STATIC_FILES[name])
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
        if parsed.path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _serve_static(self, name: str):
        if name not in _STATIC_FILES:
            raise FeedbackError("USAGE", f"未知静态文件：{name}", {"path": name})
        path = STATIC_DIR / name
        if not path.is_file():
            raise FeedbackError("IO_ERROR", f"静态文件缺失：{name}", {"path": str(path)})
        # 本机单用户工具：静态资源禁缓存，避免改版后浏览器拿旧 JS
        self._send(200, path.read_bytes(), _STATIC_FILES[name], {"Cache-Control": "no-store"})

    def _serve_image(self, batch_id: str, rel_path: str):
        if not rel_path:
            raise FeedbackError("VALIDATION_ERROR", "缺少 image path", {"path": "path"})
        # Validate path safety before revealing batch membership / existence.
        norm_rel, abs_path = resolve_under_root(self._root(), rel_path, "image_path")
        con = _open_read(self._store())
        try:
            _require_active_batch(con, batch_id)
            known = con.execute(
                "SELECT 1 FROM images WHERE batch_id = ? AND rel_path = ?", (batch_id, norm_rel)
            ).fetchone()
        finally:
            con.close()
        if known is None:
            raise FeedbackError(
                "VALIDATION_ERROR", "图片路径不属于该批次", {"batch_id": batch_id, "path": rel_path}
            )
        if not abs_path.is_file():
            raise FeedbackError("IMAGE_NOT_FOUND", f"图片文件不存在：{norm_rel}", {"path": norm_rel})
        ctype = "image/jpeg"
        if abs_path.suffix.lower() == ".png":
            ctype = "image/png"
        self._send(200, abs_path.read_bytes(), ctype, {"Cache-Control": "private, max-age=3600"})

    # -- POST --------------------------------------------------------------
    def _read_body_with_early_pause(self, length: int) -> bytes:
        """分块读大请求体；客户端若已发取消标记/早停，尽快放弃剩余字节。"""
        chunks = []
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(262144, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
            with _UPLOAD_JOBS_LOCK:
                if any(j.get("early_cancel") for j in _UPLOAD_JOBS.values()):
                    self.close_connection = True  # 请求体未读完，必须断开避免污染 keep-alive
                    raise FeedbackError("UPLOAD_CANCELLED", "上传已取消")
        return b"".join(chunks)

    def _read_json_body(self, max_bytes: int = MAX_BODY) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0:
            raise FeedbackError("VALIDATION_ERROR", "请求体为空", {})
        if length > max_bytes:
            self.close_connection = True  # 请求体不会读完整，keep-alive 必须断开
            raise FeedbackError("VALIDATION_ERROR", "请求体过大", {"length": length})
        raw = self._read_body_with_early_pause(length) if length > 4_000_000 else self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise FeedbackError("VALIDATION_ERROR", f"请求 JSON 解析失败：{exc}", {}) from exc
        if not isinstance(obj, dict):
            raise FeedbackError("VALIDATION_ERROR", "请求体必须是 JSON 对象", {})
        return obj

    def do_POST(self):  # noqa: N802
        parsed = urlsplit(self.path)
        parts = [unquote(p) for p in parsed.path.split("/") if p]
        try:
            # 上传接口带 base64 图片，放宽请求体上限
            # 上传 / 识别窗（带 base64 图片）放宽请求体上限，其它接口仍用默认 1MB
            limit = UPLOAD_BODY_MAX if (parts[:2] == ["api", "upload"] or parts[:2] == ["api", "ocr"]) else MAX_BODY
            body = self._read_json_body(limit)
            if parts == ["api", "settings", "recognition"]:
                rules = body.get("rules")
                if not isinstance(rules, dict):
                    raise FeedbackError("VALIDATION_ERROR", "rules 必须是对象", {"path": "rules"})
                apply_batch_id = body.get("apply_batch_id")
                with _WRITE_LOCK:
                    con = _open_write(self._store())
                    try:
                        saved = recognition_rules.save_rules(con, rules)
                        applied = None
                        if isinstance(apply_batch_id, str) and apply_batch_id.strip():
                            applied = recognition_rules.apply_to_batch(con, apply_batch_id, saved)
                        con.commit()
                    finally:
                        con.close()
                return self._ok({"rules": saved, "applied": applied})
            if parts == ["api", "ontology", "init"]:
                with _WRITE_LOCK:
                    con = _open_write(self._store())
                    try:
                        res = ontology.init_exact_from_production_dict(con, self._root())
                        con.commit()
                    finally:
                        con.close()
                return self._ok(res)
            if parts == ["api", "ontology", "merge"]:
                field_name = body.get("field_name")
                values = body.get("values")
                canonical_value = body.get("canonical_value")
                if not isinstance(field_name, str) or not field_name.strip():
                    raise FeedbackError("VALIDATION_ERROR", "field_name 必须是非空字符串", {"path": "field_name"})
                if not isinstance(values, list) or not values:
                    raise FeedbackError("VALIDATION_ERROR", "values 必须是非空数组", {"path": "values"})
                if not isinstance(canonical_value, str) or not canonical_value.strip():
                    raise FeedbackError("VALIDATION_ERROR", "canonical_value 必须是非空字符串", {"path": "canonical_value"})
                with _WRITE_LOCK:
                    con = _open_write(self._store())
                    try:
                        res = ontology.merge(con, field_name, values, canonical_value)
                        con.commit()
                        res["training"] = delivery.sync_training(con, self._root())
                    finally:
                        con.close()
                return self._ok(res)
            if parts == ["api", "training", "sync"]:
                batch_id = body.get("batch_id")
                with _WRITE_LOCK:
                    con = _open_write(self._store())
                    try:
                        res = {"training": delivery.sync_training(con, self._root())}
                        if isinstance(batch_id, str) and batch_id.strip():
                            res["batch"] = delivery.sync_batch(con, self._root(), batch_id)
                        con.commit()
                    finally:
                        con.close()
                return self._ok(res)
            if parts == ["api", "train", "jobs"]:
                # 新建训练任务（立即返回；训练在子进程里跑）
                jobs = train_jobs.list_jobs(self._root())
                active = [j for j in jobs if j.get("status") in train_jobs.ACTIVE_STATUSES]
                if active:
                    raise FeedbackError("TRAIN_BUSY", f"已有训练任务在进行中：{active[0].get('id')}"[:200],
                                        {"job_id": active[0].get("id")})
                job = train_jobs.create_job(self._root(), body or {})
                return self._ok({"job": job})
            if len(parts) == 5 and parts[:3] == ["api", "train", "jobs"] and parts[4] == "stop":
                res = train_jobs.stop_job(self._root(), parts[3])
                return self._ok(res)
            if len(parts) == 5 and parts[:3] == ["api", "train", "jobs"] and parts[4] in (
                "rename", "start", "delete", "schedule-stop", "cancel-schedule"
            ):
                job_id, action = parts[3], parts[4]
                if action == "rename":
                    name = str(body.get("name") or "").strip()
                    if not name:
                        raise FeedbackError("VALIDATION_ERROR", "名称不能为空", {"path": "name"})
                    return self._ok({"job": train_jobs.rename_job(self._root(), job_id, name)})
                if action == "start":
                    return self._ok(train_jobs.start_job(self._root(), job_id))
                if action == "delete":
                    return self._ok(train_jobs.delete_job(
                        self._root(), job_id, delete_model=bool(body.get("delete_model"))
                    ))
                if action == "schedule-stop":
                    return self._ok(train_jobs.schedule_stop(
                        self._root(), job_id,
                        at=body.get("at"), after_minutes=body.get("after_minutes"),
                    ))
                if action == "cancel-schedule":
                    return self._ok(train_jobs.cancel_schedule(self._root(), job_id))
            if parts == ["api", "ocr", "test"]:
                category = str(body.get("category") or "").strip()
                name = str(body.get("name") or "image.jpg")
                data_b64 = body.get("data_b64")
                model_id = str(body.get("model") or ocr_test.MODEL_BASELINE).strip()
                if category not in ocr_test.CAT_DIR:
                    raise FeedbackError("VALIDATION_ERROR", "category 必须是 hard 或 daily", {"path": "category"})
                if not isinstance(data_b64, str) or not data_b64:
                    raise FeedbackError("VALIDATION_ERROR", "缺少 data_b64", {"path": "data_b64"})
                job = ocr_test.start_job(self._root(), category, name, data_b64, model_id)
                return self._ok({"job": {"id": job["id"], "status": job["status"]}})
            if len(parts) == 5 and parts[:3] == ["api", "train", "models"] and parts[4] == "export":
                return self._ok({"ok": True, **self._export_model_sync(parts[3])})
            if len(parts) == 5 and parts[:3] == ["api", "train", "models"] and parts[4] == "export-job":
                eid = "exp_" + uuid.uuid4().hex[:12]
                ejob = {
                    "job_id": eid, "model_id": parts[3], "status": "running",
                    "pct": 0, "stage": "排队中", "message": "", "inference_dir": "",
                }
                with _EXPORT_JOBS_LOCK:
                    _EXPORT_JOBS[eid] = ejob
                t = threading.Thread(target=self._export_worker, args=(ejob,), daemon=True,
                                     name=f"export-{eid}")
                t.start()
                return self._ok({"job_id": eid, "status": "running"})
            if len(parts) == 4 and parts[:3] == ["api", "train", "models"] and parts[3] == "export-all":
                # 一键导出：所有还没权重文件的模型都重新导出
                from .. import train_env as tenv  # noqa: PLC0415
                from .. import train_runner as tr  # noqa: PLC0415
                root = self._root()
                py = tenv.resolve_train_python(root)
                results = []
                for m in train_jobs.list_models(root):
                    mid = str(m.get("id") or "")
                    jd = root / "runs" / "trains" / mid
                    if not mid or not (jd / "job.json").is_file():
                        continue
                    infer = root / "runs" / "models" / mid / "inference"
                    if ocr_test._model_weights_ready(infer):
                        results.append({"id": mid, "ok": True, "skipped": True})
                        continue
                    try:
                        tjob = tr.Job(jd)
                        cfg = jd / "config.yml"
                        best = tr._find_best_model(jd / "output") or None
                        if best is None or not cfg.is_file():
                            results.append({"id": mid, "ok": False, "error": "缺 config.yml 或训练权重"})
                            continue
                        env = tr._train_env(tjob, py)
                        tr.export_inference(tjob, cfg, env, best, py)
                        ok = ocr_test._model_weights_ready(infer)
                        results.append({"id": mid, "ok": ok, "error": "" if ok else "导出后仍无权重文件（见日志）"})
                    except Exception as exc:  # noqa: BLE001
                        results.append({"id": mid, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
                return self._ok({"results": results})
            if parts == ["api", "decide"]:
                return self._handle_decide(body)
            if parts == ["api", "undo"]:
                return self._handle_undo(body)
            if parts == ["api", "record", "recheck"]:
                return self._handle_record_recheck(body)
            if parts == ["api", "record", "recrop"]:
                return self._handle_record_recrop(body)
            if parts == ["api", "record", "bbox"]:
                return self._handle_record_bbox(body)
            if parts == ["api", "record", "reject-row"]:
                return self._handle_record_reject_row(body)
            if parts == ["api", "record", "vlm-opinion"]:
                return self._handle_record_vlm_opinion(body)
            if parts == ["api", "record", "flag"]:
                return self._handle_record_flag(body)
            if parts == ["api", "upload", "session"]:
                return self._handle_upload_session_create(body)
            if (len(parts) == 5 and parts[:2] == ["api", "upload"] and parts[2] == "session"
                    and parts[4] in ("file", "start", "cancel")):
                handler = {
                    "file": self._handle_upload_session_file,
                    "start": self._handle_upload_session_start,
                    "cancel": self._handle_upload_session_cancel,
                }[parts[4]]
                return handler(parts[3], body)
            if parts == ["api", "upload"]:
                return self._handle_upload(body)
            if len(parts) == 4 and parts[:2] == ["api", "upload"] and parts[3] in (
                "pause", "resume", "cancel"
            ):
                return self._handle_upload_control(parts[2], parts[3])
            if parts == ["api", "dict", "approve"]:
                return self._handle_dict_approve(body)
            if parts == ["api", "dict", "reject"]:
                return self._handle_dict_reject(body)
            if parts == ["api", "dict", "mark-ambiguous"]:
                return self._handle_dict_mark_ambiguous(body)
            if parts == ["api", "dict", "check"]:
                return self._handle_dict_check(body)
            if parts == ["api", "memory", "export"]:
                return self._handle_memory_export(body)
            if parts == ["api", "memory", "purge"]:
                return self._handle_memory_purge(body)
            if parts == ["api", "memory", "rebuild"]:
                return self._handle_memory_rebuild(body)
            if len(parts) == 4 and parts[:2] == ["api", "batch"] and parts[3] == "memory":
                return self._handle_batch_memory(parts[2])
            if len(parts) == 4 and parts[:2] == ["api", "batch"] and parts[3] == "delete":
                return self._handle_batch_delete(parts[2], body)
            if len(parts) == 4 and parts[:2] == ["api", "batch"] and parts[3] == "reocr":
                return self._handle_batch_reocr(parts[2], body)
            if len(parts) == 4 and parts[:2] == ["api", "batch"] and parts[3] == "prune-rows":
                return self._handle_batch_prune_rows(parts[2])
            if len(parts) == 4 and parts[:2] == ["api", "batch"] and parts[3] == "auto-na":
                return self._handle_batch_auto_na(parts[2], body)
            if len(parts) == 4 and parts[:2] == ["api", "batch"] and parts[3] == "geometry-audit":
                return self._handle_geometry_audit(parts[2], body)
            if parts == ["api", "dict", "confirm"]:
                return self._handle_dict_confirm(body)
            if parts == ["api", "dict", "add"]:
                return self._handle_dict_add(body)
            if parts == ["api", "dict", "delete"]:
                return self._handle_dict_delete(body)
            if parts == ["api", "dict", "edit"]:
                return self._handle_dict_edit(body)
            if parts == ["api", "dict", "suggest-batch"]:
                return self._handle_dict_suggest_batch(body)
            if parts == ["api", "whole-table", "preview"]:
                return self._handle_whole_table_preview(body)
            if parts == ["api", "whole-table", "execute"]:
                return self._handle_whole_table_execute(body)
            raise FeedbackError("USAGE", f"未知接口：{parsed.path}", {"path": parsed.path})
        except FeedbackError as err:
            return self._send_error(err)
        except sqlite3.Error as exc:
            return self._send_error(db_error(exc, "数据库错误"))
        except Exception as exc:  # noqa: BLE001
            return self._send_error(FeedbackError("INTERNAL", f"未预期错误：{type(exc).__name__}: {exc}", {}))

    def _handle_decide(self, body: dict):
        record_id = body.get("record_id")
        action = body.get("action")
        if not isinstance(record_id, str) or not record_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "record_id 必须是非空字符串", {"path": "record_id"})
        if not isinstance(action, str) or not action.strip():
            raise FeedbackError("VALIDATION_ERROR", "action 必须是非空字符串", {"path": "action"})
        value = body.get("value")
        if value is not None and not isinstance(value, str):
            raise FeedbackError("VALIDATION_ERROR", "value 必须是字符串或 null", {"path": "value"})
        reason = body.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise FeedbackError("VALIDATION_ERROR", "reason 必须是字符串或 null", {"path": "reason"})
        source = body.get("source") or "manual"
        candidate_ref = body.get("candidate_ref")
        reviewer = body.get("reviewer")
        supersede = bool(body.get("supersede", False))
        action_key = action.strip().lower()

        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                # 字段归一：直径符号变体 → Ø；炉号分隔符（点/逗号/空格）→ 「、」
                rec0 = con.execute(
                    "SELECT field_name, final_value FROM review_records WHERE record_id=?",
                    (record_id,),
                ).fetchone()
                if rec0:
                    _fname = rec0["field_name"]
                    if value is not None:
                        value = _norm_diameter_symbol(_fname, value)
                        value = _norm_furnace_value(_fname, value)
                    if action_key in ("confirm", "keep-original", "keep_original"):
                        fv = _norm_diameter_symbol(_fname, rec0["final_value"])
                        fv = _norm_furnace_value(_fname, fv)
                        if fv != (rec0["final_value"] or ""):
                            con.execute(
                                "UPDATE review_records SET final_value=? WHERE record_id=?",
                                (fv, record_id),
                            )
                if body.get("strict_validation") and action_key in ("submit", "confirm", "keep-original"):
                    rec = con.execute(
                        "SELECT field_name, field_type, final_value FROM review_records WHERE record_id=?",
                        (record_id,),
                    ).fetchone()
                    if rec:
                        check_val = value if action_key == "submit" else (
                            rec["final_value"] if action_key == "confirm" else value
                        )
                        if check_val is not None:
                            err_msg = _validate_field_value(con, rec["field_name"], rec["field_type"], check_val)
                            if err_msg:
                                raise FeedbackError("VALIDATION_ERROR", err_msg, {
                                    "field_name": rec["field_name"], "value": check_val,
                                })
                result = review_mod.decide(
                    con,
                    self._root(),
                    record_id,
                    action,
                    value=value,
                    reason=reason,
                    source=source,
                    candidate_ref=candidate_ref,
                    reviewer=reviewer,
                    supersede=supersede,
                )
                corpus_info = None
                warnings: list[dict] = []
                if action_key in ("confirm", "submit", "keep-original", "keep_original") and result.get(
                    "review_status"
                ) in ("confirmed", "corrected", "keep_original"):
                    try:
                        corpus_info = self.server.corpus.record(con, record_id)
                    except Exception as exc:  # noqa: BLE001 - decision already committed
                        corpus_info = {
                            "record_id": record_id,
                            "recorded": False,
                            "warnings": [
                                {
                                    "record_id": record_id,
                                    "code": "CORPUS_ERROR",
                                    "message": f"{type(exc).__name__}: {exc}",
                                }
                            ],
                        }
                    warnings.extend((corpus_info or {}).get("warnings") or [])
                dict_candidate = None
                if result.get("review_status") in ("corrected", "confirmed", "keep_original"):
                    field_row = con.execute(
                        "SELECT field_name FROM review_records WHERE record_id=?", (record_id,)
                    ).fetchone()
                    # WebUI 停用加工要求 OCR→真值映射（保留生产识别端词典不变）
                    if field_row and field_row["field_name"] != "加工要求":
                        try:
                            dict_candidate = dict_csv.generate_from_decision(con, self._root(), record_id, result)
                        except Exception as exc:  # noqa: BLE001
                            dict_candidate = {"created": False, "error": f"{type(exc).__name__}: {exc}"}
                            warnings.append({"code": "DICT_CANDIDATE_ERROR", "message": str(exc), "record_id": record_id})
                # 实时自动交付：按人工复核值归档裁图 + 同步 CSV / 训练字形字典与 rec_gt.txt
                # defer_delivery=True（批量确认时用）：逐条决策先跳过交付同步，结束后调用一次 /api/training/sync 统一交付
                delivery_info = None
                if result.get("review_status") in ("corrected", "confirmed", "keep_original") and not body.get("defer_delivery"):
                    try:
                        delivery_info = delivery.sync_batch(con, self._root(), result.get("batch_id") or self._batch_of(con, record_id))
                        delivery_info["training"] = delivery.sync_training(con, self._root())
                    except Exception as exc:  # noqa: BLE001 - 决策已提交，交付同步失败只告警
                        delivery_info = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                        warnings.append({"code": "DELIVERY_ERROR", "message": str(exc), "record_id": record_id})
                    if isinstance(delivery_info, dict) and delivery_info.get("ok") is not False:
                        # 本条记录的重命名归档路径（前端给行打「已归档」标识用）
                        delivery_info["labeled_crop"] = delivery.labeled_rel_for(
                            self._root(), record_id, result.get("final_value"), delivery.label_dir_map(con))
                summary = batch_summary(con, result.get("batch_id") or self._batch_of(con, record_id))
            finally:
                con.close()
        data = {
            "decision": result,
            "summary": summary,
            "corpus": corpus_info,
            "dict_candidate": dict_candidate,
            "delivery": delivery_info,
            "warnings": warnings,
        }
        self._ok(data, idempotent=bool(result.get("idempotent")), warnings=warnings or None)

    def _handle_undo(self, body: dict):
        record_id = body.get("record_id")
        if not isinstance(record_id, str) or not record_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "record_id 必须是非空字符串", {"path": "record_id"})
        reviewer = body.get("reviewer")
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                row = con.execute("SELECT * FROM review_records WHERE record_id = ?", (record_id,)).fetchone()
                if row is None:
                    raise FeedbackError("RECORD_NOT_FOUND", f"记录不存在：{record_id}", {"record_id": record_id})
                batch_id = row["batch_id"]
                if row["review_status"] == "pending":
                    return self._ok(
                        {
                            "undone": False,
                            "supported": False,
                            "record_id": record_id,
                            "message": "当前记录仍为 pending（skip 仅追加事件，store 不支持撤销 skip）",
                            "summary": batch_summary(con, batch_id),
                        }
                    )
                event = con.execute(
                    "SELECT * FROM review_events WHERE record_id = ? ORDER BY event_id DESC LIMIT 1", (record_id,)
                ).fetchone()
                payload = _parse_json(event["payload"], {}) if event is not None else {}
                prev_status = payload.get("previous_status")
                prev_value = payload.get("previous_value")

                def _unsupported(message: str):
                    return self._ok(
                        {
                            "undone": False,
                            "supported": False,
                            "record_id": record_id,
                            "message": message,
                            "summary": batch_summary(con, batch_id),
                        }
                    )

                if prev_status not in ("confirmed", "corrected", "keep_original", "rejected"):
                    return _unsupported(
                        "store 状态机不支持撤销到 pending（append-only，无 pending 回退）；"
                        "可用 --supersede 覆盖为其他值"
                    )

                # Find the superseded correction version to preserve candidate adoption on undo.
                prev_correction = con.execute(
                    "SELECT * FROM correction_records WHERE record_id = ? AND decision_seq = ?",
                    (record_id, int(payload.get("decision_seq") or 1) - 1),
                ).fetchone()
                prev_source = "manual"
                prev_candidate_ref = None
                if prev_correction is not None and prev_correction["action"] == "adopt_candidate":
                    prev_source = "candidate"
                    prev_candidate_ref = prev_correction["candidate_source"]

                if prev_status in ("confirmed", "corrected") and prev_value != row["final_value"]:
                    if prev_value is None or str(prev_value).strip() == "":
                        return _unsupported(
                            f"上一版本 final_value 为空（{prev_value!r}），review submit 不接受空值，无法通过 supersede 恢复"
                        )
                    # Restore the previous effective value via a superseding submit.
                    result = review_mod.decide(
                        con,
                        self._root(),
                        record_id,
                        "submit",
                        value=str(prev_value),
                        reason="webui undo",
                        source=prev_source,
                        candidate_ref=prev_candidate_ref,
                        reviewer=reviewer,
                        supersede=True,
                    )
                    if prev_status == "confirmed":
                        # submit leaves status=corrected when the value changed; promote back to confirmed.
                        result = review_mod.decide(
                            con,
                            self._root(),
                            record_id,
                            "confirm",
                            reason="webui undo",
                            source="manual",
                            reviewer=reviewer,
                            supersede=True,
                        )
                elif prev_status == "confirmed":
                    result = review_mod.decide(
                        con,
                        self._root(),
                        record_id,
                        "confirm",
                        reason="webui undo",
                        source="manual",
                        reviewer=reviewer,
                        supersede=True,
                    )
                elif prev_status == "corrected":
                    # Value already equals the previous final value: re-assert corrected status.
                    result = review_mod.decide(
                        con,
                        self._root(),
                        record_id,
                        "submit",
                        value=str(prev_value),
                        reason="webui undo",
                        source=prev_source,
                        candidate_ref=prev_candidate_ref,
                        reviewer=reviewer,
                        supersede=True,
                    )
                elif prev_status == "keep_original":
                    result = review_mod.decide(
                        con,
                        self._root(),
                        record_id,
                        "keep-original",
                        reason="webui undo",
                        source="manual",
                        reviewer=reviewer,
                        supersede=True,
                    )
                else:  # rejected
                    result = review_mod.decide(
                        con,
                        self._root(),
                        record_id,
                        "reject",
                        reason="webui undo",
                        source="manual",
                        reviewer=reviewer,
                        supersede=True,
                    )
                try:
                    corpus_info = self.server.corpus.record(con, record_id)
                except Exception as exc:  # noqa: BLE001
                    corpus_info = {"record_id": record_id, "recorded": False, "warnings": [{"code": "CORPUS_ERROR", "message": str(exc)}]}
                warnings = (corpus_info or {}).get("warnings") or []
                summary = batch_summary(con, batch_id)
            finally:
                con.close()
        self._ok(
            {
                "undone": True,
                "supported": True,
                "record_id": record_id,
                "decision": result,
                "corpus": corpus_info,
                "summary": summary,
                "warnings": warnings,
            },
            idempotent=bool(result.get("idempotent")),
            warnings=warnings or None,
        )

    def _handle_record_flag(self, body: dict):
        """Toggle the user flag (⚑) on a record for later lookup / batch re-annotation."""
        record_id = body.get("record_id")
        if not isinstance(record_id, str) or not record_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "record_id 必须是非空字符串", {"path": "record_id"})
        reviewer = body.get("reviewer")
        note = body.get("note")
        if note is not None and not isinstance(note, str):
            raise FeedbackError("VALIDATION_ERROR", "note 必须是字符串或 null", {"path": "note"})
        # flagged: explicit bool, or omit to toggle.
        flagged = body.get("flagged")
        if flagged is not None and not isinstance(flagged, bool):
            raise FeedbackError("VALIDATION_ERROR", "flagged 必须是布尔值或 null（切换）", {"path": "flagged"})
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with _WRITE_LOCK:
            con = _open_write(self._store())  # ensures user_flags table exists (schema.sql)
            try:
                row = con.execute(
                    "SELECT 1 FROM review_records WHERE record_id = ?", (record_id,)
                ).fetchone()
                if row is None:
                    raise FeedbackError("RECORD_NOT_FOUND", f"记录不存在：{record_id}", {"record_id": record_id})
                cur = con.execute(
                    "SELECT flagged, note FROM user_flags WHERE record_id = ?", (record_id,)
                ).fetchone()
                new_flagged = bool(cur["flagged"]) if cur else False
                if flagged is None:
                    new_flagged = not new_flagged
                else:
                    new_flagged = flagged
                con.execute(
                    """
                    INSERT INTO user_flags (record_id, flagged, note, reviewer, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(record_id) DO UPDATE SET
                      flagged = excluded.flagged,
                      note = CASE WHEN excluded.note IS NOT NULL THEN excluded.note ELSE user_flags.note END,
                      reviewer = excluded.reviewer,
                      updated_at = excluded.updated_at
                    """,
                    (record_id, 1 if new_flagged else 0, note, reviewer, now),
                )
                # Audit: user_flags row itself records reviewer/updated_at; review_events has a
                # fixed CHECK whitelist that doesn't include flag events, so skip it here.
                con.commit()
            finally:
                con.close()
        self._ok({"record_id": record_id, "flagged": new_flagged})

    def _handle_record_recheck(self, body: dict):
        """外框线误识二次检查：bbox 向内收缩后重跑单格 OCR（rapid 或 vlm）。

        无候选时保持 pending 留在队列由人工决定（用户 2026-12-31 要求：
        不自动舍弃，避免把想复核的格提前删掉）。
        """
        import cv2

        record_id = body.get("record_id")
        if not isinstance(record_id, str) or not record_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "record_id 必须是非空字符串", {"path": "record_id"})
        try:
            inset = float(body.get("inset", 0.18))
        except (TypeError, ValueError):
            inset = 0.18
        inset = max(0.08, min(0.35, inset))
        engine = str(body.get("engine") or "rapid").strip().lower()
        if engine not in ("rapid", "vlm"):
            raise FeedbackError("VALIDATION_ERROR", "engine 必须是 rapid 或 vlm", {"path": "engine"})
        con = _open_read(self._store())
        try:
            row = con.execute(
                """SELECT r.*, i.kind AS image_kind
                   FROM review_records r JOIN images i ON i.image_id=r.image_id
                   WHERE r.record_id=?""",
                (record_id,),
            ).fetchone()
        finally:
            con.close()
        if row is None:
            raise FeedbackError("RECORD_NOT_FOUND", f"记录不存在：{record_id}", {"record_id": record_id})
        geom = self._geometry()
        grids = geom._get_grids()
        bbox = _parse_bbox(row["bbox"])
        if bbox is not None:
            img = grids._image(row["image_path"])
            reason = None
        elif geom.allow_grid_fallback:
            img, bbox, reason = grids.locate(row["image_path"], row["image_kind"], row["grid_row"], row["grid_col"])
        else:
            img, bbox, reason = None, None, "BBOX_MISSING_OR_INVALID"
        if reason is not None or bbox is None:
            raise FeedbackError("BBOX_ERROR", f"无法定位当前格：{reason}", {"reason": reason})
        x0, y0, x1, y1 = [int(v) for v in bbox]
        w, h = x1 - x0, y1 - y0
        is_furnace = row["field_name"] == "炉号"
        is_order = row["field_name"] == "订单编号"
        if is_order:
            # 订单编号扁长框：纵向仍内缩去框线，横向向右多读一列覆盖镜片种类区域
            dy = max(2, int(round(h * inset)))
            wx0, _, wx1, _ = _order_wide_bbox(bbox, img.shape[1])
            inner = [wx0, y0 + dy, wx1, y1 - dy]
        elif is_furnace:
            # 炉号手写可能写出格子：横向略微外扩多读一点，纵向仍内缩去框线
            pad_x = min(18, max(6, int(round(w * 0.10))))
            dy = max(2, int(round(h * inset)))
            inner = [max(0, x0 - pad_x), y0 + dy, min(img.shape[1], x1 + pad_x), y1 - dy]
        else:
            dx, dy = max(2, int(round(w * inset))), max(2, int(round(h * inset)))
            inner = [x0 + dx, y0 + dy, x1 - dx, y1 - dy]
        if inner[2] - inner[0] < 8 or inner[3] - inner[1] < 8:
            raise FeedbackError("BBOX_ERROR", "内缩后区域过小", {"inner": inner})
        crop = img[inner[1]:inner[3], inner[0]:inner[2]]
        ch = crop.shape[0]
        if ch < 90:
            scale = 2 if ch < 55 else 1.5
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        cands = []
        engine_error = None
        if engine == "vlm":
            from .. import vlm as vlm_mod  # noqa: PLC0415
            try:
                api_key = vlm_mod.get_api_key(self._root())
                prompt = vlm_mod._build_prompt(row["field_name"], row["field_type"],
                                               int(row["grid_row"]), row["image_kind"])
                ok, buf = cv2.imencode(".jpg", crop)
                if ok:
                    messages = [{"role": "user", "content": [
                        {"type": "image_url",
                         "image_url": {"url": vlm_mod.encode_image_bytes(buf.tobytes(), "image/jpeg")}},
                        {"type": "text", "text": prompt},
                    ]}]
                    model = os.environ.get("VLM_MODEL") or vlm_mod.DEFAULT_MODEL
                    res = vlm_mod.chat(model, messages, api_key, max_tokens=2048)
                    raw_val = vlm_mod._parse_opinion(res["content"], row["field_name"])
                    val = (vlm_mod._normalize_number_text(raw_val, grids.mod())
                           if row["field_type"] == "number" else raw_val)
                    if val:
                        if is_furnace:
                            val = recognition_rules.parse_furnace_value(val) or str(val)
                        cands = [{"value": str(val), "score": 1.0}]
            except Exception as exc:  # noqa: BLE001 - VLM 调用失败退回候选由人工判断
                engine_error = f"{type(exc).__name__}: {exc}"
        else:
            with _WRITE_LOCK:
                rec = getattr(self.server, "_recheck_rec", None)
                if rec is None:
                    rec = grids.mod().load_rec()
                    self.server._recheck_rec = rec
                res = rec(crop)
            txts = list(getattr(res, "txts", None) or [])
            scores = list(getattr(res, "scores", None) or [])
            # 数字格只保留数字/0.5/空值形态；内缩后误读到表头汉字（如「报废」「亮点」）直接丢弃
            num_like = re.compile(
                r"^(?:-?\d+(?:\.\d+)?|\d+(?:\.{1,}|氵|シ|：|;|；|。)|\.+|0[^\d.]*|NA|[-－—/\\]+)$",
                re.IGNORECASE,
            )
            if is_order:
                # 订单编号是非闭集标识符：扁长框读到的文本直接作为候选，交人工/字典判断
                cands = [
                    {"value": str(t).strip(), "score": round(float(s), 3)}
                    for t, s in zip(txts, scores)
                    if str(t).strip() and len(str(t).strip()) <= 120
                ]
            elif is_furnace:
                # 炉号候选：归一化分隔符（点/逗号 → 「、」），保留数字段供人工判断
                cands = []
                for t, s in zip(txts, scores):
                    t = str(t).strip()
                    if not t or not re.fullmatch(r"[0-9、,，.．\s]+|无", t):
                        continue
                    canon = recognition_rules.parse_furnace_value(t)
                    cands.append({"value": canon or t, "score": round(float(s), 3)})
            else:
                cands = [
                    {"value": str(t).strip(), "score": round(float(s), 3)}
                    for t, s in zip(txts, scores)
                    if str(t).strip() and num_like.fullmatch(str(t).strip())
                ]
            cands.sort(key=lambda c: -c["score"])
        # 用户 2026-12-31 要求：不再「内缩重检无结果且 VLM 判空 → 自动舍弃」。
        # 无候选时保持 pending 留在队列里，由人工决定（填值/NA 或舍弃），
        # 避免把想复核的格提前删掉。
        self._ok({
            "record_id": record_id,
            "original": row["raw_ocr"],
            "bbox": bbox,
            "inner_bbox": inner,
            "inset": inset,
            "engine": engine,
            "candidates": cands,
            "best": cands[0] if cands else None,
            "engine_error": engine_error,
        })

    def _handle_record_vlm_opinion(self, body: dict):
        """按需对单格跑一次 VLM，写入 suggested_candidates（不受 TARGET_FLAGS 限制）。"""
        import cv2

        record_id = body.get("record_id")
        if not isinstance(record_id, str) or not record_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "record_id 必须是非空字符串", {"path": "record_id"})
        con = _open_read(self._store())
        try:
            row = con.execute(
                """SELECT r.*, i.kind AS image_kind
                   FROM review_records r JOIN images i ON i.image_id=r.image_id
                   WHERE r.record_id=?""",
                (record_id,),
            ).fetchone()
        finally:
            con.close()
        if row is None:
            raise FeedbackError("RECORD_NOT_FOUND", f"记录不存在：{record_id}")
        if row["review_status"] != "pending":
            raise FeedbackError("VALIDATION_ERROR", "仅待核对格可按需跑 VLM")
        geom = self._geometry()
        grids = geom._get_grids()
        bbox = _parse_bbox(row["bbox"])
        if bbox is not None:
            img = grids._image(row["image_path"])
        elif geom.allow_grid_fallback:
            img, bbox, reason = grids.locate(row["image_path"], row["image_kind"],
                                             row["grid_row"], row["grid_col"])
            if reason is not None or bbox is None:
                raise FeedbackError("BBOX_ERROR", f"无法定位当前格：{reason}", {"reason": reason})
        else:
            raise FeedbackError("BBOX_ERROR", "当前格无权威坐标，无法跑 VLM")
        x0, y0, x1, y1 = [int(v) for v in bbox]
        if row["field_name"] == "炉号":
            pad_x = min(18, max(6, int(round((x1 - x0) * 0.10))))
            x0, x1 = max(0, x0 - pad_x), min(img.shape[1], x1 + pad_x)
        elif row["field_name"] == "订单编号":
            x0, _, x1, _ = _order_wide_bbox(bbox, img.shape[1])
        crop = img[y0:y1, x0:x1]
        if crop.shape[0] < 90:
            scale = 2 if crop.shape[0] < 55 else 1.5
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        ok, buf = cv2.imencode(".jpg", crop)
        if not ok:
            raise FeedbackError("BBOX_ERROR", "裁图编码失败")
        from .. import vlm as vlm_mod  # noqa: PLC0415
        try:
            api_key = vlm_mod.get_api_key(self._root())
            model = os.environ.get("VLM_MODEL") or vlm_mod.DEFAULT_MODEL
            prompt = vlm_mod._build_prompt(row["field_name"], row["field_type"],
                                           int(row["grid_row"]), row["image_kind"])
            messages = [{"role": "user", "content": [
                {"type": "image_url",
                 "image_url": {"url": vlm_mod.encode_image_bytes(buf.tobytes(), "image/jpeg")}},
                {"type": "text", "text": prompt},
            ]}]
            res = vlm_mod.chat(model, messages, api_key, max_tokens=2048)
            raw_val = vlm_mod._parse_opinion(res["content"], row["field_name"])
            val = (vlm_mod._normalize_number_text(raw_val, grids.mod())
                   if row["field_type"] == "number" else raw_val)
        except vlm_mod.VlmCallError as exc:
            raise FeedbackError("VLM_CALL_FAILED", str(exc)) from exc
        if val is None:
            raise FeedbackError("VLM_NON_NUMERIC", f"VLM 返回无法解析为数字：{raw_val!r}")
        if row["field_name"] == "炉号":
            val = recognition_rules.parse_furnace_value(val) or str(val)
        source = vlm_mod.candidate_source(model)
        candidate = {"value": str(val), "reason": f"VLM {model} 单格判读候选", "source": source}
        _, new_list = vlm_mod._merge_candidate(row["suggested_candidates"], source, candidate)
        with _WRITE_LOCK:
            wcon = _open_write(self._store())
            try:
                wcon.execute(
                    "UPDATE review_records SET suggested_candidates=? WHERE record_id=? AND review_status='pending'",
                    (vlm_mod._canonical(new_list), record_id),
                )
            finally:
                wcon.close()
        self._ok({"record_id": record_id, "value": str(val), "candidates": new_list})

    def _evidence_bbox_for(self, row) -> list[int] | None:
        """从批次 evidence（ocr_evidence.json）取该记录的提取期原始 bbox。

        日报表（daily）的 grid_row 是「过滤后保留行号」，与网格带号不是一一对应（dr_extract 会跳空行），
        不能按 grid_row 反推网格带（会落到表头带）→ 提取期 evidence 的 bbox 才是权威坐标。
        """
        try:
            con = _open_read(self._store())
            try:
                b = con.execute("SELECT output_dir FROM batches WHERE batch_id=?", (row["batch_id"],)).fetchone()
            finally:
                con.close()
            if not b or not b[0]:
                return None
            ev_path = self._root() / str(b[0]) / "ocr_evidence.json"
            if not ev_path.is_file():
                return None
            cache = getattr(self.server, "_evidence_cache", None)
            if cache is None:
                cache = {}
                self.server._evidence_cache = cache
            key = str(ev_path)
            mtime = ev_path.stat().st_mtime
            hit = cache.get(key)
            if not hit or hit[0] != mtime:
                data = json.loads(ev_path.read_text(encoding="utf-8"))
                idx = {}
                for rec in (data.get("records") or []):
                    try:
                        idx[(int(rec.get("grid_row") or 0), int(rec.get("grid_col") or 0),
                             str(rec.get("field_name") or ""))] = rec.get("bbox")
                    except (TypeError, ValueError):
                        continue
                cache[key] = (mtime, idx)
                hit = cache[key]
            bb = hit[1].get((int(row["grid_row"]), int(row["grid_col"]), str(row["field_name"])))
            if isinstance(bb, (list, tuple)) and len(bb) == 4:
                return [int(v) for v in bb]
        except Exception:  # noqa: BLE001
            return None
        return None

    def _handle_record_recrop(self, body: dict):
        """手动重拆本格：恢复/重算该格的 bbox 并写回复核记录（只由人工点「重拆此格」触发）。

        daily（加硬镀膜镜片检验日报表）：grid_row 是过滤后行号 ≠ 网格带号，
        直接用 grids.locate(grid_row) 会落到表头带——所以优先回填 evidence 原始 bbox，
        没有 evidence 时用当前 bbox 中心吸附到最近的网格带。
        hard（加硬生产记录表）：grid_row 与网格带一一对应，沿用 grids.locate。
        """
        record_id = body.get("record_id")
        if not isinstance(record_id, str) or not record_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "record_id 必须是非空字符串", {"path": "record_id"})
        con = _open_read(self._store())
        try:
            row = con.execute(
                """SELECT r.record_id, r.batch_id, r.image_path, r.grid_row, r.grid_col, r.field_name, r.bbox,
                          i.kind AS image_kind
                   FROM review_records r JOIN images i ON i.image_id = r.image_id
                   WHERE r.record_id = ?""",
                (record_id,),
            ).fetchone()
        finally:
            con.close()
        if row is None:
            raise FeedbackError("RECORD_NOT_FOUND", f"记录不存在：{record_id}", {"record_id": record_id})
        old = _parse_bbox(row["bbox"])
        kind = row["image_kind"]
        from .. import grid_constraints  # noqa: PLC0415
        rcon = _open_read(self._store())
        try:
            peers = [
                dict(x) for x in rcon.execute(
                    """SELECT r.image_path, r.grid_row, r.field_name, r.raw_ocr, r.field_type
                       FROM review_records r JOIN images i ON i.image_id = r.image_id
                       WHERE r.batch_id = ? AND r.image_path = ? AND r.grid_row = ?""",
                    (row["batch_id"], row["image_path"], row["grid_row"]),
                ).fetchall()
            ]
        finally:
            rcon.close()
        verdict = grid_constraints.classify_rows(peers, kind=kind).get(
            (row["image_path"], int(row["grid_row"]))
        )
        if verdict and verdict[0] != "valid":
            raise FeedbackError(
                "RECROP_INVALID_ROW",
                f"本行被拆格约束判为{verdict[0]}（{verdict[1]}），重拆此格无效；请用「清理表头/废格」",
                {"label": verdict[0], "reason": verdict[1]},
            )
        grids = self._geometry()._get_grids()
        new_bbox = None
        source = ""
        if kind == "daily":
            # 1) 同行 y 众数 + 同列 x 众数：单格被拆歪时拉回网格约束
            box_rows = []
            rcon = _open_read(self._store())
            try:
                box_rows = [
                    dict(x) for x in rcon.execute(
                        """SELECT r.image_path, r.grid_row, r.grid_col, r.bbox
                           FROM review_records r JOIN images i ON i.image_id = r.image_id
                           WHERE r.batch_id = ? AND r.image_path = ?""",
                        (row["batch_id"], row["image_path"]),
                    ).fetchall()
                ]
            finally:
                rcon.close()
            consensus = grid_constraints.snap_bbox(
                box_rows, image_path=row["image_path"],
                grid_row=int(row["grid_row"]), grid_col=int(row["grid_col"]), current=old,
            )
            if consensus is not None and (old is None or max(abs(a - b) for a, b in zip(consensus, old)) > 4):
                new_bbox, source = consensus, "row_col_consensus"
            # 2) 众数与当前一致时，回退 evidence 原始 bbox
            ev = self._evidence_bbox_for(row) if new_bbox is None else None
            if ev is not None:
                new_bbox, source = ev, "evidence"
            elif new_bbox is None and old is not None:
                try:
                    grid = grids._grid(row["image_path"], kind)
                    ys = list(grid.get("ys") or [])
                    xs = list(grid.get("xs") or [])
                    if len(ys) >= 2 and len(xs) >= 2:
                        cy = (old[1] + old[3]) / 2.0
                        cx = (old[0] + old[2]) / 2.0
                        bi = next((i for i in range(len(ys) - 1) if ys[i] <= cy <= ys[i + 1]), None)
                        if bi is None:
                            bi = min(range(len(ys) - 1), key=lambda i: abs((ys[i] + ys[i + 1]) / 2.0 - cy))
                        bj = next((j for j in range(len(xs) - 1) if xs[j] <= cx <= xs[j + 1]), None)
                        if bj is None:
                            bj = min(range(len(xs) - 1), key=lambda j: abs((xs[j] + xs[j + 1]) / 2.0 - cx))
                        new_bbox = [int(xs[bj]) + 3, int(ys[bi]) + 3, int(xs[bj + 1]) - 3, int(ys[bi + 1]) - 3]
                        source = "snap"
                except Exception:  # noqa: BLE001
                    new_bbox = None
        if new_bbox is None:
            _img, bbox, reason = grids.locate(row["image_path"], kind, row["grid_row"], row["grid_col"])
            if reason is not None or bbox is None:
                raise FeedbackError("RECROP_FAILED", f"按表格线重拆失败：{reason}", {"reason": reason})
            new_bbox, source = [int(v) for v in bbox], "grid"
        changed = list(old or []) != new_bbox
        if changed:
            with _WRITE_LOCK:
                wcon = _open_write(self._store())
                try:
                    wcon.execute("UPDATE review_records SET bbox=? WHERE record_id=?",
                                 (json.dumps(new_bbox), record_id))
                    wcon.commit()
                finally:
                    wcon.close()
        self._ok({"record_id": record_id, "old_bbox": old, "bbox": new_bbox, "changed": changed, "source": source})

    def _handle_record_bbox(self, body: dict):
        """人工微调单格 bbox：支持直接给 bbox 或给 dx/dy/dw/dh 增量。"""
        record_id = body.get("record_id")
        if not isinstance(record_id, str) or not record_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "record_id 必须是非空字符串", {"path": "record_id"})
        con = _open_read(self._store())
        try:
            row = con.execute("SELECT bbox FROM review_records WHERE record_id=?", (record_id,)).fetchone()
        finally:
            con.close()
        if row is None:
            raise FeedbackError("RECORD_NOT_FOUND", f"记录不存在：{record_id}", {"record_id": record_id})
        old = _parse_bbox(row["bbox"])
        if "bbox" in body:
            raw = body["bbox"]
            if not isinstance(raw, (list, tuple)) or len(raw) != 4:
                raise FeedbackError("VALIDATION_ERROR", "bbox 必须是 4 个整数", {"path": "bbox"})
            try:
                new = [int(v) for v in raw]
            except (TypeError, ValueError):
                raise FeedbackError("VALIDATION_ERROR", "bbox 必须是 4 个整数", {"path": "bbox"}) from None
        elif old is not None:
            try:
                dx = int(body.get("dx") or 0)
                dy = int(body.get("dy") or 0)
                dw = int(body.get("dw") or 0)
                dh = int(body.get("dh") or 0)
            except (TypeError, ValueError):
                raise FeedbackError("VALIDATION_ERROR", "dx/dy/dw/dh 必须是整数", {"path": "dx"}) from None
            new = [old[0] + dx - dw, old[1] + dy - dh, old[2] + dx + dw, old[3] + dy + dh]
        else:
            raise FeedbackError("BBOX_ERROR", "当前记录没有 bbox，无法微调")
        if new[2] - new[0] < 12 or new[3] - new[1] < 8:
            raise FeedbackError("VALIDATION_ERROR", "微调后格子过小", {"bbox": new})
        with _WRITE_LOCK:
            wcon = _open_write(self._store())
            try:
                wcon.execute("UPDATE review_records SET bbox=? WHERE record_id=?",
                             (json.dumps(new), record_id))
            finally:
                wcon.close()
        self._ok({"record_id": record_id, "old_bbox": old, "bbox": new, "changed": old != new})

    def _handle_record_reject_row(self, body: dict):
        """舍弃当前整行（拆表废行/误拆行）：逐格标为已拒绝，保留审计可撤销。"""
        record_id = body.get("record_id")
        if not isinstance(record_id, str) or not record_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "record_id 必须是非空字符串", {"path": "record_id"})
        reason = body.get("reason") or "拆表废行，人工舍弃"
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                row = con.execute(
                    "SELECT batch_id, image_id, grid_row FROM review_records WHERE record_id=?",
                    (record_id,),
                ).fetchone()
                if row is None:
                    raise FeedbackError("RECORD_NOT_FOUND", f"记录不存在：{record_id}")
                targets = [r[0] for r in con.execute(
                    "SELECT record_id FROM review_records "
                    "WHERE batch_id=? AND image_id=? AND grid_row=? AND review_status='pending'",
                    (row["batch_id"], row["image_id"], row["grid_row"]),
                ).fetchall()]
                for rid in targets:
                    review_mod.decide(
                        con, self._root(), rid, "reject",
                        reason=str(reason), source="manual",
                    )
            finally:
                con.close()
        self._ok({"record_id": record_id, "grid_row": row["grid_row"], "rejected": len(targets)})

    def _export_model_sync(self, job_id: str, progress=None) -> dict:
        """同步导出单模型，progress(pct, stage) 上报阶段进度。"""
        from .. import train_env as tenv  # noqa: PLC0415
        from .. import train_runner as tr  # noqa: PLC0415
        root = self._root()
        jd = root / "runs" / "trains" / job_id
        if not (jd / "job.json").is_file():
            raise FeedbackError("JOB_NOT_FOUND", f"训练任务不存在：{job_id}", {"job_id": job_id})
        tjob = tr.Job(jd)
        py = tenv.resolve_train_python(root)
        cfg = jd / "config.yml"
        best = tr._find_best_model(jd / "output") or None
        if best is None or not cfg.is_file():
            raise FeedbackError("MODEL_NOT_FOUND", "找不到可导出的训练权重（output/best_accuracy）或 config.yml",
                                {"job_id": job_id})
        env = tr._train_env(tjob, py)
        infer = tr.export_inference(tjob, cfg, env, best, py, progress=progress)
        if not ocr_test._model_weights_ready(infer):
            raise FeedbackError("EXPORT_FAILED", "导出命令执行了但目录里仍没有权重文件（inference.pdiparams/.pdmodel），见 runs/trains/<id>/log.txt",
                                {"job_id": job_id})
        return {"inference_dir": infer.relative_to(root).as_posix() if infer.is_relative_to(root) else str(infer)}

    def _export_worker(self, ejob: dict):
        def progress(pct, stage):
            ejob["pct"] = int(pct)
            ejob["stage"] = str(stage)
        try:
            res = self._export_model_sync(ejob["model_id"], progress=progress)
            ejob["inference_dir"] = res["inference_dir"]
            ejob["status"] = "done"
            ejob["pct"] = 100
            ejob["stage"] = "完成"
        except Exception as exc:  # noqa: BLE001
            ejob["status"] = "error"
            ejob["stage"] = "失败"
            ejob["message"] = f"{type(exc).__name__}: {exc}"

    def _handle_batch_auto_na(self, batch_id: str, body: dict):
        """一键 NA：OCR 为空且 VLM 无有效值的 pending 格直接 tag NA（留审计可撤销）。"""
        root = self._root()
        ids = body.get("record_ids")
        if ids is not None and not isinstance(ids, list):
            raise FeedbackError("VALIDATION_ERROR", "record_ids 必须是数组", {"path": "record_ids"})
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                _require_active_batch(con, batch_id)
                res = recognition_rules.auto_tag_na(con, root, batch_id, ids)
                summary = batch_summary(con, batch_id)
            finally:
                con.close()
        return self._ok({**res, "summary": summary})

    def _handle_batch_prune_rows(self, batch_id: str):
        """按拆格约束清理表头行/废行：把对应 pending 记录标为 cancelled（留审计，可撤销）。"""
        from .. import grid_constraints  # noqa: PLC0415
        root = self._root()
        con = _open_read(self._store())
        try:
            _require_active_batch(con, batch_id)
            rows = [
                dict(r)
                for r in con.execute(
                    """SELECT r.record_id, r.image_path, r.grid_row, r.field_name, r.raw_ocr,
                              r.field_type, r.review_status, i.kind AS image_kind
                       FROM review_records r JOIN images i ON i.image_id = r.image_id
                       WHERE r.batch_id = ? AND r.review_status = 'pending'
                       ORDER BY r.image_path, r.grid_row, r.grid_col""",
                    (batch_id,),
                ).fetchall()
            ]
        finally:
            con.close()
        per_image: dict[tuple[str, str], list[dict]] = {}
        for r in rows:
            per_image.setdefault((r["image_path"], r["image_kind"]), []).append(r)
        verdicts: dict[tuple[str, int], tuple[str, str]] = {}
        for (image_path, kind), group in per_image.items():
            verdicts.update(grid_constraints.classify_rows(group, kind=kind))
        invalid = [k for k, v in verdicts.items() if v[0] != "valid"]
        cancel_ids = {
            r["record_id"] for r in rows
            if verdicts.get((r["image_path"], int(r["grid_row"])), ("valid", ""))[0] != "valid"
        }
        with _WRITE_LOCK:
            wcon = _open_write(self._store())
            try:
                for r in rows:
                    if r["record_id"] not in cancel_ids:
                        continue
                    label, reason = verdicts[(r["image_path"], int(r["grid_row"]))]
                    review_mod.decide(
                        wcon, root, r["record_id"], "cancel",
                        reason=f"拆格约束：{reason}", reviewer="constraint",
                    )
            finally:
                wcon.close()
        con = _open_read(self._store())
        try:
            summary = batch_summary(con, batch_id)
        finally:
            con.close()
        self._ok({
            "batch_id": batch_id,
            "cancelled": len(cancel_ids),
            "invalid_rows": [
                {"image_path": k[0], "grid_row": k[1], "label": verdicts[k][0], "reason": verdicts[k][1]}
                for k in sorted(invalid)
            ],
            "remaining_pending": summary.get("pending_work", summary.get("pending", 0)),
        })

    # -- 上传新表（识别 → 入库 → 可选 VLM / golden 整表标注） ----------------
    def _pdf_to_jpegs(self, raw: bytes, stem: str, out_dir: Path, *, dpi: int = 300) -> list[Path]:
        """把扫描 PDF 逐页渲染为 JPEG，供既有图片 OCR/标注链路直接使用。"""
        import pymupdf  # noqa: PLC0415 - 仅在上传 PDF 时惰性加载

        mat = pymupdf.Matrix(dpi / 72.0, dpi / 72.0)
        out: list[Path] = []
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            multi = doc.page_count > 1
            for i, page in enumerate(doc, 1):
                pix = page.get_pixmap(matrix=mat, colorspace=pymupdf.csRGB, alpha=False)
                name = f"{stem}_p{i}.jpg" if multi else f"{stem}.jpg"
                p = out_dir / name
                k = 1
                while p.exists():
                    p = out_dir / f"{p.stem}_{k}.jpg"
                    k += 1
                pix.save(str(p), jpg_quality=95)
                out.append(p)
        return out

    def _create_upload_job(self, body: dict) -> str:
        category = body.get("category")
        if category not in UPLOAD_CATEGORIES:
            raise FeedbackError(
                "VALIDATION_ERROR",
                f"category 必须是 {'/'.join(UPLOAD_CATEGORIES)}",
                {"path": "category"},
            )
        files = body.get("files")
        if not isinstance(files, list) or not files:
            raise FeedbackError("VALIDATION_ERROR", "files 必须是非空数组", {"path": "files"})
        golden = body.get("golden")
        if golden is not None and not isinstance(golden, dict):
            raise FeedbackError("VALIDATION_ERROR", "golden 必须是对象或 null", {"path": "golden"})
        run_vlm = bool(body.get("run_vlm"))
        job_id = "up_" + uuid.uuid4().hex[:12]
        ctrl = _UploadControl()
        total_bytes = sum(len(str(f.get("data_b64") or "")) * 3 // 4 for f in files)
        pdf_count = sum(
            1 for f in files
            if str(f.get("name") or "").lower().endswith(".pdf") or str(f.get("data_b64") or "")[:8] == "JVBERi0x"
        )
        job = {
            "job_id": job_id,
            "control": ctrl,
            "status": "queued",
            "paused": False,
            "done_images": 0,
            "total_images": 0,
            "pct": 0,
            "file_count": len(files),
            "pdf_count": pdf_count,
            "total_bytes": total_bytes,
            "stage": "",
            "message": "排队中…",
            "category": category,
            "run_vlm": run_vlm,
            "golden": bool(golden),
            "files": [],
            "batch_id": None,
            "records": None,
            "vlm": None,
            "golden_apply": None,
            "error": None,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with _UPLOAD_JOBS_LOCK:
            _UPLOAD_JOBS[job_id] = job
        t = threading.Thread(
            target=self._upload_worker,
            args=(job, body, category),
            daemon=True,
            name=f"upload-{job_id}",
        )
        job["thread"] = t
        t.start()
        return job_id

    def _handle_upload(self, body: dict):
        job_id = self._create_upload_job(body)
        self._ok({"job_id": job_id, "status": "queued"})

    def _handle_upload_session_create(self, body: dict):
        category = body.get("category")
        if category not in UPLOAD_CATEGORIES:
            raise FeedbackError(
                "VALIDATION_ERROR",
                f"category 必须是 {'/'.join(UPLOAD_CATEGORIES)}",
                {"path": "category"},
            )
        sid = "us_" + uuid.uuid4().hex[:12]
        now = time.time()
        with _UPLOAD_SESSIONS_LOCK:
            stale = [
                k for k, v in _UPLOAD_SESSIONS.items()
                if now - v.get("ts", 0) > _SESSION_TTL_SECONDS
            ]
            for k in stale:
                _UPLOAD_SESSIONS.pop(k, None)
            _UPLOAD_SESSIONS[sid] = {
                "sid": sid, "category": category, "files": [],
                "total_b64": 0, "ts": now,
            }
        self._ok({"session_id": sid, "category": category})

    def _handle_upload_session_file(self, sid: str, body: dict):
        with _UPLOAD_SESSIONS_LOCK:
            session = _UPLOAD_SESSIONS.get(sid)
        if session is None:
            raise FeedbackError("SESSION_NOT_FOUND", f"上传会话不存在或已过期：{sid}", {"session_id": sid})
        name = str(body.get("name") or "image.jpg")
        data_b64 = body.get("data_b64")
        if not isinstance(data_b64, str) or not data_b64:
            raise FeedbackError("VALIDATION_ERROR", f"文件缺少 data_b64：{name}", {"name": name})
        if len(data_b64) > _SESSION_FILE_B64_MAX:
            raise FeedbackError("VALIDATION_ERROR", f"单个文件过大：{name}", {"name": name})
        if session["total_b64"] + len(data_b64) > _SESSION_TOTAL_B64_MAX:
            raise FeedbackError("VALIDATION_ERROR", "本次上传总量超限，请分批上传", {"session_id": sid})
        session["files"].append({"name": name, "data_b64": data_b64})
        session["total_b64"] += len(data_b64)
        session["ts"] = time.time()
        self._ok({
            "session_id": sid,
            "received": len(session["files"]),
            "total_bytes": session["total_b64"] * 3 // 4,
        })

    def _handle_upload_session_start(self, sid: str, body: dict):
        with _UPLOAD_SESSIONS_LOCK:
            session = _UPLOAD_SESSIONS.pop(sid, None)
        if session is None:
            raise FeedbackError("SESSION_NOT_FOUND", f"上传会话不存在或已过期：{sid}", {"session_id": sid})
        if not session["files"]:
            raise FeedbackError("VALIDATION_ERROR", "上传会话中没有文件", {"session_id": sid})
        job_id = self._create_upload_job({
            "category": session["category"],
            "files": session["files"],
            "golden": body.get("golden"),
            "run_vlm": bool(body.get("run_vlm")),
            "pdf_dpi": body.get("pdf_dpi"),
        })
        self._ok({"job_id": job_id, "status": "queued",
                  "file_count": len(session["files"])})

    def _handle_upload_session_cancel(self, sid: str, body: dict):
        with _UPLOAD_SESSIONS_LOCK:
            removed = _UPLOAD_SESSIONS.pop(sid, None) is not None
        self._ok({"session_id": sid, "cancelled": removed})

    def _handle_upload_control(self, job_id: str, action: str):
        with _UPLOAD_JOBS_LOCK:
            job = _UPLOAD_JOBS.get(job_id)
        if job is None:
            raise FeedbackError("JOB_NOT_FOUND", f"上传任务不存在：{job_id}", {"job_id": job_id})
        ctrl = job.get("control")
        if ctrl is None:
            raise FeedbackError("JOB_NOT_FOUND", f"上传任务已结束：{job_id}", {"job_id": job_id})
        if action == "pause":
            if not ctrl.pause():
                raise FeedbackError("VALIDATION_ERROR", "任务已取消，无法打断")
            job["paused"] = True
            job["message"] = "已打断，等待继续…"
        elif action == "resume":
            if not ctrl.resume():
                raise FeedbackError("VALIDATION_ERROR", "任务已取消，无法继续")
            job["paused"] = False
            job["message"] = "已继续，处理中…"
        else:
            ctrl.cancel()
            job["paused"] = False
            job["message"] = "取消中…"
        self._ok({"job_id": job_id, "action": action, "paused": bool(ctrl.paused)})

    def _upload_worker(self, job: dict, body: dict, category: str):
        root = self._root()
        store = self._store()
        ctrl = job["control"]
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = root / "runs" / "webui_uploads" / f"{ts}_{job['job_id']}"

        def set_stage(stage: str, message: str):
            job["stage"] = stage
            job["status"] = "running"
            job["message"] = message

        def check_pause():
            ctrl.checkpoint(lambda: set_stage(job.get("stage") or "save", "已打断，等待继续…"))

        try:
            # 1) 落盘保存上传文件
            set_stage("save", "保存上传文件…")
            cat_dir = base / UPLOAD_CATEGORIES[category]
            cat_dir.mkdir(parents=True, exist_ok=True)
            saved = []
            saved_fmt: dict[str, str] = {}
            files_in = [f for f in (body.get("files") or []) if isinstance(f, dict)]
            try:
                pdf_dpi = max(150, min(600, int(body.get("pdf_dpi") or 300)))
            except (TypeError, ValueError):
                pdf_dpi = 300
            for fi, f in enumerate(files_in, 1):
                check_pause()
                job["pct"] = 4 + int(14 * (fi - 1) / max(1, len(files_in)))
                name = str(f.get("name") or "image.jpg")
                name = _SAFE_NAME_RE.sub("_", name) or "image.jpg"
                if not name.lower().endswith((".jpg", ".jpeg", ".pdf")):
                    name += ".jpg"
                if name.lower().endswith(".jpeg"):
                    name = name[:-5] + ".jpg"
                data_b64 = f.get("data_b64")
                if not isinstance(data_b64, str) or not data_b64:
                    raise FeedbackError("VALIDATION_ERROR", f"文件缺少 data_b64：{name}", {"name": name})
                try:
                    raw = base64.b64decode(data_b64)
                except Exception as exc:  # noqa: BLE001
                    raise FeedbackError("VALIDATION_ERROR", f"base64 解码失败：{name}（{exc}）", {"name": name}) from exc
                if not raw:
                    raise FeedbackError("VALIDATION_ERROR", f"文件为空：{name}", {"name": name})
                stem = Path(name).stem
                if name.lower().endswith(".pdf") or raw[:4] == b"%PDF":
                    set_stage("save", f"渲染 PDF（{pdf_dpi} DPI，{fi}/{len(files_in)}）：{name}")
                    out_imgs = self._pdf_to_jpegs(raw, stem, cat_dir, dpi=pdf_dpi)
                    if not out_imgs:
                        raise FeedbackError("VALIDATION_ERROR", f"PDF 无可渲染页面：{name}", {"name": name})
                    for p in out_imgs:
                        saved.append(p)
                        saved_fmt[p.relative_to(root).as_posix()] = "pdf"
                    continue
                p = cat_dir / name
                k = 1
                while p.exists():
                    p = cat_dir / f"{stem}_{k}.jpg"
                    k += 1
                p.write_bytes(raw)
                saved.append(p)
                saved_fmt[p.relative_to(root).as_posix()] = "jpg"
            if not saved:
                raise FeedbackError("VALIDATION_ERROR", "没有可保存的 .jpg 图片或 PDF 页面", {})
            job["files"] = [s.relative_to(root).as_posix() for s in saved]
            (base / "upload_formats.json").write_text(
                json.dumps(saved_fmt, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            # 2) OCR 识别 + 证据入库（evidence sha 幂等）
            total_mb = sum(p.stat().st_size for p in saved) / 1048576
            set_stage("recognize", f"运行 OCR 识别（{len(saved)} 张，约 {total_mb:.1f} MB）…")
            from evidence.ocr_adapter import run_adapter  # noqa: PLC0415 - 惰性加载重依赖
            from ..ingest import ingest_evidence

            def on_image(path: str, done: int, total: int):
                check_pause()
                job["done_images"] = done
                job["total_images"] = total
                job["pct"] = 18 + int(62 * done / max(1, total))
                set_stage("recognize", f"运行 OCR 识别（{done + 1}/{total} 张）…")

            # src 必须是「含类别子目录的父目录」（adapter 按 src/<类别名>/*.jpg 收集）
            src = base
            out = base / "ocr_out"
            evidence, metrics = run_adapter(
                root, src, out, out / "ocr_evidence.json", before_image=on_image
            )
            check_pause()
            with _WRITE_LOCK:
                con = _open_write(store)
                try:
                    result = ingest_evidence(con, root, evidence, source_label="webui_upload")
                    # 表尾跨格整表统计等区域规则即时生效：pending 格自动取消（等价 NA，可撤销）
                    if result.get("batch_id"):
                        recognition_rules.apply_to_batch(con, result["batch_id"])
                finally:
                    con.close()
            batch_id = result.get("batch_id")
            job["batch_id"] = batch_id
            job["records"] = result.get("records_total")
            job["reused"] = bool(result.get("idempotent"))

            # 2.5) 人工纠错记忆即时套用（零训练：同字段同 OCR 串曾人工改过 → 直接给候选）
            if batch_id:
                from .. import memory as memory_mod

                with _WRITE_LOCK:
                    con = _open_write(store)
                    try:
                        job["memory"] = memory_mod.apply_memory_to_batch(con, root, batch_id)
                    finally:
                        con.close()

            # 3) 可选：VLM 候选（只写 suggested_candidates，不改 final_value）
            check_pause()
            if job["run_vlm"] and batch_id:
                set_stage("vlm", "运行 VLM 候选（较慢，调用大模型 API）…")
                from .. import vlm as vlm_mod

                try:
                    # VLM 逐条短事务写候选，不占全局写锁：避免阻塞删除/核对等操作数分钟
                    con = _open_write(store)

                    def vlm_progress(done, total):
                        job["pct"] = 78 + int(12 * done / max(1, total))
                        set_stage("vlm", f"运行 VLM 候选（{done}/{total}，较慢，调用大模型 API）…")

                    def vlm_gate(_ctrl=job.get("control")):
                        if _ctrl is None:
                            return None
                        try:
                            _ctrl.checkpoint(
                                lambda: set_stage(job.get("stage") or "vlm", "已打断，等待继续…")
                            )
                        except _UploadCancelled:
                            return "stop"
                        return None

                    try:
                        vlm_data = vlm_mod.run_opinions(
                            con, root, batch_id, progress=vlm_progress, gate=vlm_gate
                        )
                    finally:
                        con.close()
                    if vlm_data.get("interrupted"):
                        raise _UploadCancelled("用户取消上传")
                    job["vlm"] = {
                        k: vlm_data.get(k)
                        for k in ("candidates_written", "no_opinion", "skipped", "errors")
                        if k in vlm_data
                    }
                except Exception as exc:  # noqa: BLE001 - VLM 失败不阻塞标注主流程
                    job["vlm"] = {"error": f"{type(exc).__name__}: {exc}"}

            # 4) 可选：golden xlsx 整表自动标注后直接进核对
            check_pause()
            golden = body.get("golden")
            if golden and batch_id:
                set_stage("golden", "按 golden 整表自动标注…")
                gname = _SAFE_NAME_RE.sub("_", str(golden.get("name") or "golden.xlsx")) or "golden.xlsx"
                if not gname.lower().endswith(".xlsx"):
                    gname += ".xlsx"
                gdir = base / "golden"
                gdir.mkdir(parents=True, exist_ok=True)
                gp = gdir / gname
                try:
                    raw = base64.b64decode(golden.get("data_b64") or "")
                except Exception as exc:  # noqa: BLE001
                    raise FeedbackError("VALIDATION_ERROR", f"golden xlsx base64 解码失败：{exc}", {}) from exc
                if not raw:
                    raise FeedbackError("VALIDATION_ERROR", "golden xlsx 内容为空", {})
                gp.write_bytes(raw)
                sheet = str(golden.get("sheet") or "").strip()
                group = str(golden.get("group") or "").strip()
                if not sheet or not group:
                    raise FeedbackError("VALIDATION_ERROR", "golden 模式需要 sheet 名和组号（如 sheet=27, group=E）", {})
                with _WRITE_LOCK:
                    con = _open_write(store)
                    try:
                        kinds = {r["kind"] for r in con.execute(
                            "SELECT DISTINCT kind FROM images WHERE batch_id=?", (batch_id,)
                        ).fetchall()}
                        if kinds - {"hard"}:
                            raise FeedbackError(
                                "VALIDATION_ERROR",
                                "整表对照仅支持加硬生产记录表批次；当前批次含类型 " + ",".join(sorted(kinds)),
                                {"kinds": sorted(kinds)},
                            )
                        golden_data = whole_table.load_golden_rows(gp, sheet, group)
                        plan = whole_table.build_plan(con, batch_id, golden_data, only_diff=False)
                        items = [
                            it for it in (plan.get("items") or [])
                            if it.get("record_id") and it.get("action") in ("confirm", "submit", "supersede_submit")
                        ]
                        okc, failc, _res = self._apply_whole_table_items(con, batch_id, items)
                    finally:
                        con.close()
                job["golden_apply"] = {
                    "xlsx": gp.relative_to(root).as_posix(),
                    "sheet": sheet,
                    "group": group,
                    "golden_rows": plan.get("golden_rows"),
                    "mapped_rows": plan.get("mapped_rows"),
                    "applied": okc,
                    "failed": failc,
                    "mode": "candidate_only",
                    "warnings": plan.get("warnings") or [],
                }

            # 4.5) 空值自动 NA：进标注台前，OCR 与 VLM 均判空的格直接 tag NA
            #（空值等价 NA，不进训练数据；留审计可撤销）
            if batch_id:
                with _WRITE_LOCK:
                    con = _open_write(store)
                    try:
                        job["auto_na"] = recognition_rules.auto_tag_na(con, root, batch_id)
                    finally:
                        con.close()

            job["status"] = "done"
            job["stage"] = "done"
            msg = f"完成：批次 {batch_id}（{job['records']} 条记录）"
            if job.get("auto_na", {}).get("tagged"):
                msg += f"；空值自动 NA {job['auto_na']['tagged']} 格"
            if job["golden_apply"]:
                msg += f"；golden 候选 {job['golden_apply']['applied']} 条 / 失败 {job['golden_apply']['failed']}（仅候选，需人工确认）"
            job["message"] = msg
        except _UploadCancelled:
            job["status"] = "cancelled"
            job["paused"] = False
            job["stage"] = "cancelled"
            job["pct"] = 0
            if job.get("batch_id"):
                job["message"] = "已取消后续识别，已完成部分保留为批次"
            else:
                job["message"] = "已取消上传，未入库"
                if base.is_dir():
                    shutil.rmtree(base, ignore_errors=True)
        except Exception as exc:  # noqa: BLE001 - 后台线程兜底
            job["status"] = "error"
            job["paused"] = False
            job["error"] = f"{type(exc).__name__}: {exc}"
            job["message"] = f"上传失败：{exc}"

    # -- 批次删除（软删除 + 清理上传原图） --------------------------------
    def _handle_batch_delete(self, batch_id: str, body: dict):
        remove_files = body.get("remove_files", True) is not False
        root = self._root()
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                row = _require_active_batch(con, batch_id)
                source_dir = str(row["source_dir"] or "").replace("\\", "/")
                evidence_sha = str(row["evidence_sha256"])
                deleted_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                # 追加审计表有 APPEND_ONLY 触发器不可删；这里仅软删除批次并释放
                # evidence_sha256 唯一约束，保证同一张图重传时能生成干净的新批次。
                con.execute(
                    "UPDATE batches SET deleted_at = ?, evidence_sha256 = ? WHERE batch_id = ?",
                    (deleted_at, f"{evidence_sha}||deleted:{uuid.uuid4().hex[:12]}", batch_id),
                )
            finally:
                con.close()
        removed_files = 0
        removed_dir = None
        if remove_files and source_dir.startswith("runs/webui_uploads/"):
            parts = source_dir.split("/")
            # 只清理 runs/webui_uploads/<时间戳>_<job_id> 这类上传任务目录
            if len(parts) == 3 and re.fullmatch(r"\d{8}_\d{6}_up_[a-z0-9]+", parts[2]):
                target = root / "runs" / "webui_uploads" / parts[2]
                if target.is_dir():
                    removed_files = sum(1 for p in target.rglob("*") if p.is_file())
                    shutil.rmtree(target)
                    removed_dir = target.relative_to(root).as_posix()
        return self._ok({
            "deleted": True,
            "batch_id": batch_id,
            "deleted_at": deleted_at,
            "files_removed": removed_files,
            "files_dir": removed_dir,
        })

    # -- 坐标自检：重跑 bbox 内 OCR，检出文字与裁图不一致的记录 -------------
    def _handle_geometry_audit(self, batch_id: str, body: dict):
        con = _open_read(self._store())
        try:
            _require_active_batch(con, batch_id)
        finally:
            con.close()
        job_id = "audit_" + uuid.uuid4().hex[:12]
        job = {
            "job_id": job_id,
            "status": "queued",
            "stage": "",
            "message": "坐标自检排队中…",
            "category": "audit",
            "run_vlm": False,
            "golden": False,
            "files": [],
            "old_batch_id": batch_id,
            "batch_id": None,
            "records": None,
            "reused": False,
            "vlm": None,
            "golden_apply": None,
            "audit": None,
            "error": None,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with _UPLOAD_JOBS_LOCK:
            _UPLOAD_JOBS[job_id] = job
        t = threading.Thread(
            target=self._geometry_audit_worker,
            args=(job, batch_id, body.get("limit")),
            daemon=True,
            name=f"audit-{job_id}",
        )
        job["thread"] = t
        t.start()
        return self._ok({"job_id": job_id, "status": "queued"})

    def _geometry_audit_worker(self, job: dict, batch_id: str, limit):
        from .. import geometry_audit  # noqa: PLC0415

        try:
            job["status"] = "running"
            job["stage"] = "audit"
            job["message"] = "重跑每格 bbox 内 OCR 并比对原始记录…"

            def prog(done, total):
                job["message"] = f"坐标自检中 {done}/{total} 格…"

            con = _open_read(self._store())
            try:
                res = geometry_audit.check_batch(con, self._root(), batch_id, limit=limit, progress=prog)
            finally:
                con.close()
            job["audit"] = res
            job["records"] = res["checked"]
            job["status"] = "done"
            job["stage"] = "done"
            job["message"] = (
                f"坐标自检完成：一致 {res['ok']}/{res['checked']}"
                f"（{round((res['match_rate'] or 0) * 100, 1)}%），"
                f"不一致 {res['mismatch']}，无法判定 {res['unreadable']}，无坐标 {res['no_bbox']}"
            )
        except Exception as exc:  # noqa: BLE001
            job["status"] = "error"
            job["error"] = f"{type(exc).__name__}: {exc}"
            job["message"] = f"坐标自检失败：{exc}"

    # -- 重新 OCR（沿用批次已入库原图，重跑识别） ---------------------------
    def _handle_batch_reocr(self, batch_id: str, body: dict):
        root = self._root()
        con = _open_read(self._store())
        try:
            _require_active_batch(con, batch_id)
            images = [
                {"rel_path": r["rel_path"], "kind": r["kind"]}
                for r in con.execute(
                    "SELECT rel_path, kind FROM images WHERE batch_id = ? ORDER BY rel_path",
                    (batch_id,),
                ).fetchall()
            ]
        finally:
            con.close()
        if not images:
            raise FeedbackError("VALIDATION_ERROR", "该批次没有可用原图，无法重新 OCR", {"batch_id": batch_id})
        kinds = {i["kind"] for i in images}
        if kinds == {"hard"}:
            category = "hard"
        elif kinds == {"daily"}:
            category = "daily"
        else:
            raise FeedbackError(
                "VALIDATION_ERROR",
                "批次含混合表类型，无法自动选择识别类别：" + ",".join(sorted(kinds)),
                {"kinds": sorted(kinds)},
            )
        for img in images:
            _rel, abs_path = resolve_under_root(root, img["rel_path"], "image_path")
            if not abs_path.is_file():
                raise FeedbackError("IMAGE_NOT_FOUND", f"原图缺失：{img['rel_path']}", {"path": img["rel_path"]})
        job_id = "reocr_" + uuid.uuid4().hex[:12]
        job = {
            "job_id": job_id,
            "status": "queued",
            "stage": "",
            "message": "重新识别排队中…",
            "category": category,
            "run_vlm": bool(body.get("run_vlm")),
            "golden": False,
            "files": [i["rel_path"] for i in images],
            "old_batch_id": batch_id,
            "batch_id": None,
            "records": None,
            "reused": False,
            "vlm": None,
            "golden_apply": None,
            "error": None,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with _UPLOAD_JOBS_LOCK:
            _UPLOAD_JOBS[job_id] = job
        t = threading.Thread(
            target=self._reocr_worker,
            args=(job, images, category),
            daemon=True,
            name=f"reocr-{job_id}",
        )
        job["thread"] = t
        t.start()
        return self._ok({"job_id": job_id, "status": "queued"})

    def _reocr_worker(self, job: dict, images: list[dict], category: str):
        root = self._root()
        store = self._store()

        def set_stage(stage: str, message: str):
            job["stage"] = stage
            job["status"] = "running"
            job["message"] = message

        try:
            set_stage("recognize", f"重新运行 OCR 识别（{len(images)} 张）…")
            from evidence.ocr_adapter import run_adapter  # noqa: PLC0415 - 惰性加载重依赖
            from ..ingest import ingest_evidence

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            base = root / "runs" / "webui_reocr" / f"{ts}_{job['job_id']}"
            cat_dir = base / UPLOAD_CATEGORIES[category]
            cat_dir.mkdir(parents=True, exist_ok=True)
            for img in images:
                _rel, src_abs = resolve_under_root(root, img["rel_path"], "image_path")
                dst = cat_dir / Path(img["rel_path"]).name
                k = 1
                while dst.exists():
                    dst = cat_dir / f"{Path(img['rel_path']).stem}_{k}.jpg"
                    k += 1
                shutil.copy2(src_abs, dst)
            out = base / "ocr_out"
            evidence, _metrics = run_adapter(root, base, out, out / "ocr_evidence.json")
            with _WRITE_LOCK:
                con = _open_write(store)
                try:
                    result = ingest_evidence(con, root, evidence, source_label="webui_reocr")
                    # 表尾跨格整表统计等区域规则即时生效：pending 格自动取消（等价 NA，可撤销）
                    if result.get("batch_id"):
                        recognition_rules.apply_to_batch(con, result["batch_id"])
                finally:
                    con.close()
            batch_id = result.get("batch_id")
            job["batch_id"] = batch_id
            job["records"] = result.get("records_total")
            job["reused"] = bool(result.get("idempotent"))
            if batch_id:
                from .. import memory as memory_mod
                with _WRITE_LOCK:
                    con = _open_write(store)
                    try:
                        job["memory"] = memory_mod.apply_memory_to_batch(con, root, batch_id)
                    finally:
                        con.close()
            if job["run_vlm"] and batch_id:
                set_stage("vlm", "运行 VLM 候选（较慢，调用大模型 API）…")
                from .. import vlm as vlm_mod
                try:
                    # VLM 逐条短事务写候选，不占全局写锁：避免阻塞删除/核对等操作数分钟
                    con = _open_write(store)

                    def vlm_progress(done, total):
                        job["pct"] = 78 + int(12 * done / max(1, total))
                        set_stage("vlm", f"运行 VLM 候选（{done}/{total}，较慢，调用大模型 API）…")

                    def vlm_gate(_ctrl=job.get("control")):
                        if _ctrl is None:
                            return None
                        try:
                            _ctrl.checkpoint(
                                lambda: set_stage(job.get("stage") or "vlm", "已打断，等待继续…")
                            )
                        except _UploadCancelled:
                            return "stop"
                        return None

                    try:
                        vlm_data = vlm_mod.run_opinions(
                            con, root, batch_id, progress=vlm_progress, gate=vlm_gate
                        )
                    finally:
                        con.close()
                    if vlm_data.get("interrupted"):
                        raise _UploadCancelled("用户取消上传")
                    job["vlm"] = {
                        k: vlm_data.get(k)
                        for k in ("candidates_written", "no_opinion", "skipped", "errors")
                        if k in vlm_data
                    }
                except Exception as exc:  # noqa: BLE001
                    job["vlm"] = {"error": f"{type(exc).__name__}: {exc}"}
            if batch_id and not job["reused"]:
                with _WRITE_LOCK:
                    con = _open_write(store)
                    try:
                        job["auto_na"] = recognition_rules.auto_tag_na(con, root, batch_id)
                    finally:
                        con.close()
            job["status"] = "done"
            job["stage"] = "done"
            msg = f"重新识别完成：批次 {batch_id}（{job['records']} 条记录）"
            msg += "；OCR 结果与原批次一致，沿用原人工核对结果" if job["reused"] else "；已生成新批次，旧批次仍保留"
            if job.get("auto_na", {}).get("tagged"):
                msg += f"；空值自动 NA {job['auto_na']['tagged']} 格"
            job["message"] = msg
        except Exception as exc:  # noqa: BLE001 - 后台线程兜底
            job["status"] = "error"
            job["error"] = f"{type(exc).__name__}: {exc}"
            job["message"] = f"重新识别失败：{exc}"

    @staticmethod
    def _batch_of(con, record_id: str) -> str:
        row = con.execute("SELECT batch_id FROM review_records WHERE record_id = ?", (record_id,)).fetchone()
        return row["batch_id"] if row else ""

    def _handle_whole_table_preview(self, body: dict):
        batch_id = body.get("batch_id")
        xlsx_path = body.get("xlsx_path")
        sheet = body.get("sheet")
        group = body.get("group")
        only_diff = bool(body.get("only_diff", True))
        if not isinstance(batch_id, str) or not batch_id:
            raise FeedbackError("VALIDATION_ERROR", "batch_id 必须是非空字符串", {"path": "batch_id"})
        if not isinstance(xlsx_path, str) or not xlsx_path:
            raise FeedbackError("VALIDATION_ERROR", "xlsx_path 必须是非空字符串", {"path": "xlsx_path"})
        if not isinstance(sheet, str) or not sheet:
            raise FeedbackError("VALIDATION_ERROR", "sheet 必须是非空字符串", {"path": "sheet"})
        if not isinstance(group, str) or not group:
            raise FeedbackError("VALIDATION_ERROR", "group 必须是非空字符串", {"path": "group"})
        # resolve xlsx path: allow absolute or project-relative
        xp = Path(xlsx_path)
        if not xp.is_absolute():
            xp = (self._root() / xp).resolve()
        else:
            xp = xp.resolve()
        # must be a file; allow outside root? spec says "可手输任意路径"
        con = _open_read(self._store())
        try:
            kinds = [r["kind"] for r in con.execute("SELECT DISTINCT kind FROM images WHERE batch_id=?", (batch_id,)).fetchall()]
            if not kinds:
                raise FeedbackError("BATCH_NOT_FOUND", f"批次不存在或无图片：{batch_id}", {"batch_id": batch_id})
            if any(k != "hard" for k in kinds):
                return self._ok({"supported": False, "reason": "该批次类型不支持整表对照（仅支持 kind=hard 的加硬生产记录表批次）", "kinds": kinds, "batch_id": batch_id})
            golden = whole_table.load_golden_rows(xp, sheet, group)
            plan = whole_table.build_plan(con, batch_id, golden, only_diff=only_diff)
            plan["supported"] = True
            plan["xlsx_path"] = str(xp)
            return self._ok(plan)
        finally:
            con.close()

    def _handle_whole_table_execute(self, body: dict):
        batch_id = body.get("batch_id")
        items = body.get("items")
        max_items = body.get("max_items", 200)
        apply_mode = body.get("apply_mode") or "candidate"
        sample_confirmed = bool(body.get("sample_confirmed"))
        if not isinstance(batch_id, str) or not batch_id:
            raise FeedbackError("VALIDATION_ERROR", "batch_id 必须是非空字符串", {"path": "batch_id"})
        if not isinstance(items, list) or not items:
            raise FeedbackError("VALIDATION_ERROR", "items 必须是非空数组（请先 dry-run 预览）", {"path": "items"})
        if apply_mode not in ("candidate", "truth"):
            raise FeedbackError("VALIDATION_ERROR", "apply_mode 只能是 candidate 或 truth", {"path": "apply_mode"})
        if apply_mode == "truth" and not sample_confirmed:
            raise FeedbackError("VALIDATION_ERROR", "批量落真值前必须确认抽样预览（sample_confirmed=true）", {"path": "sample_confirmed"})
        if not isinstance(max_items, int) or max_items < 1 or max_items > 500:
            max_items = 200
        if len(items) > max_items:
            raise FeedbackError("VALIDATION_ERROR", f"单次执行上限 {max_items} 条，请分批执行", {"count": len(items), "max": max_items})
        # 服务端重新计算对齐白名单，防止绕过预览提交未对齐/冲突行
        allowed = None
        xlsx_path = body.get("xlsx_path")
        sheet = body.get("sheet")
        group = body.get("group")
        if all(isinstance(x, str) and x.strip() for x in (xlsx_path, sheet, group)):
            xp = Path(xlsx_path)
            xp = (self._root() / xp).resolve() if not xp.is_absolute() else xp.resolve()
            con_r = _open_read(self._store())
            try:
                golden = whole_table.load_golden_rows(xp, sheet, group)
                plan = whole_table.build_plan(con_r, batch_id, golden)
                allowed = {
                    (it.get("record_id"), it.get("field_name"), str(it.get("golden_value", "")))
                    for it in plan["items"] if it.get("applyable") and it.get("record_id")
                }
            finally:
                con_r.close()
        elif apply_mode == "truth":
            raise FeedbackError("VALIDATION_ERROR", "批量落真值必须提供成品表路径/sheet/组以复核对齐", {"path": "xlsx_path"})
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                ok_count, fail_count, results = self._apply_whole_table_items(
                    con, batch_id, items, allowed=allowed, apply_mode=apply_mode
                )
                summary = batch_summary(con, batch_id)
            finally:
                con.close()
        self._ok({"batch_id": batch_id, "total": len(items), "ok": ok_count, "failed": fail_count,
                  "results": results, "summary": summary, "apply_mode": apply_mode})

    def _write_golden_candidate(self, con, rid: str, value, ref: str, sig_match: bool) -> dict:
        """golden 整表标注只写候选，不落 final_value（见 whole_table.write_golden_candidate）。"""
        return whole_table.write_golden_candidate(con, rid, value, ref, sig_match)

    def _apply_whole_table_items(self, con, batch_id: str, items: list, *, allowed=None, apply_mode: str = "candidate"):
        """Apply whole-table plan items inside caller's connection.

        golden 来源默认只写候选；apply_mode='truth' 且服务端复核签名对齐通过后，
        仅对白名单内记录落真值（candidate_ref 仍带 golden: 前缀，保证不污染记忆/词典学习）。
        """
        results = []
        ok_count = 0
        fail_count = 0
        for i, it in enumerate(items):
            if not isinstance(it, dict):
                fail_count += 1
                results.append({"index": i, "ok": False, "error": "item must be object"})
                continue
            rid = it.get("record_id")
            action = it.get("action")
            value = it.get("value")
            cand_ref = it.get("candidate_ref")
            supersede = bool(it.get("supersede"))
            if not rid or not action:
                fail_count += 1
                results.append({"index": i, "record_id": rid, "ok": False, "error": {"code": "VALIDATION_ERROR", "message": "缺少 record_id/action"}})
                continue
            try:
                if allowed is not None:
                    key = (rid, it.get("field_name"), str(it.get("golden_value", value if value is not None else "")))
                    if key not in allowed:
                        raise FeedbackError("ALIGNMENT_BLOCKED", "该行未通过签名对齐，已阻断", {"record_id": rid})
                if isinstance(cand_ref, str) and cand_ref.startswith("golden:"):
                    if apply_mode == "truth" and allowed is not None:
                        rec = con.execute(
                            "SELECT field_name, field_type, final_value FROM review_records WHERE record_id=?", (rid,)
                        ).fetchone()
                        if rec is None:
                            raise FeedbackError("RECORD_NOT_FOUND", f"记录不存在：{rid}")
                        value = _norm_diameter_symbol(rec["field_name"], value)
                        value = _norm_furnace_value(rec["field_name"], value)
                        field_err = _validate_field_value(con, rec["field_name"], rec["field_type"], value)
                        if field_err:
                            raise FeedbackError("VALIDATION_ERROR", field_err, {"record_id": rid, "value": value})
                        if action == "confirm" or str(rec["final_value"] or "") == str(value or ""):
                            res = review_mod.decide(con, self._root(), rid, "confirm", source="candidate",
                                                    candidate_ref=cand_ref, supersede=supersede)
                        else:
                            res = review_mod.decide(con, self._root(), rid, "submit", value=value,
                                                    source="candidate", candidate_ref=cand_ref, supersede=supersede)
                        ok_count += 1
                        results.append({"index": i, "record_id": rid, "ok": True, "mode": "truth",
                                        "review_status": res.get("review_status"), "final_value": res.get("final_value")})
                        continue
                    # 默认候选模式：不落真值、不改决策状态
                    res = self._write_golden_candidate(
                        con, rid, value, cand_ref, bool(it.get("sig_match"))
                    )
                    ok_count += 1
                    results.append({"index": i, "record_id": rid, "ok": True, **res})
                    continue
                if action == "confirm":
                    res = review_mod.decide(con, self._root(), rid, "confirm", source="manual", supersede=supersede, candidate_ref=None)
                elif action in ("submit", "supersede_submit"):
                    ref = cand_ref if isinstance(cand_ref, str) and cand_ref else None
                    res = review_mod.decide(con, self._root(), rid, "submit", value=value, source="candidate" if ref else "manual", candidate_ref=ref, supersede=True if action == "supersede_submit" else supersede)
                else:
                    raise FeedbackError("VALIDATION_ERROR", f"不支持的 action: {action}", {"action": action})
                try:
                    # do not generate dict candidates for golden refs
                    if not (isinstance(cand_ref, str) and cand_ref.startswith("golden:")):
                        if res.get("review_status") in ("corrected", "confirmed", "keep_original"):
                            dict_csv.generate_from_decision(con, self._root(), rid, res)
                except Exception:
                    pass
                try:
                    self.server.corpus.record(con, rid)
                except Exception:
                    pass
                ok_count += 1
                results.append({"index": i, "record_id": rid, "ok": True, "review_status": res.get("review_status"), "final_value": res.get("final_value"), "idempotent": res.get("idempotent")})
            except FeedbackError as err:
                fail_count += 1
                results.append({"index": i, "record_id": rid, "ok": False, "error": {"code": err.code, "message": err.message}})
            except Exception as exc:  # noqa: BLE001
                fail_count += 1
                results.append({"index": i, "record_id": rid, "ok": False, "error": {"code": "INTERNAL", "message": str(exc)}})
        return ok_count, fail_count, results

    def _handle_dict_suggest_batch(self, body: dict):
        items = body.get("items")
        if not isinstance(items, list):
            raise FeedbackError("VALIDATION_ERROR", "items 必须是数组", {"path": "items"})
        con = _open_read(self._store())
        try:
            return self._ok({"items": dict_csv.suggest_from_dict_batch(con, items, limit=1)})
        finally:
            con.close()

    def _handle_dict_edit(self, body: dict):
        candidate_id = body.get("candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "candidate_id 必须是非空字符串", {"path": "candidate_id"})
        ocr_raw = body.get("ocr_raw")
        truth = body.get("truth")
        if ocr_raw is not None and not isinstance(ocr_raw, str):
            raise FeedbackError("VALIDATION_ERROR", "ocr_raw 必须是字符串", {"path": "ocr_raw"})
        if truth is not None and not isinstance(truth, str):
            raise FeedbackError("VALIDATION_ERROR", "truth 必须是字符串", {"path": "truth"})
        reviewer = body.get("reviewer") or "webui"
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                result = dict_csv.edit_candidate(
                    con, self._root(), candidate_id, ocr_raw=ocr_raw, truth=truth, reviewer=reviewer
                )
            finally:
                con.close()
        self._ok(result)

    def _handle_memory_purge(self, body: dict):
        from .. import memory as memory_mod  # noqa: PLC0415 - 惰性加载
        batch_id = str(body.get("batch_id") or "").strip()
        if not batch_id:
            raise FeedbackError("VALIDATION_ERROR", "缺少 batch_id", {"path": "batch_id"})
        reason = str(body.get("reason") or "").strip()
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                _require_active_batch(con, batch_id)
                res = memory_mod.purge_batch_memory(con, batch_id, reason)
            finally:
                con.close()
        return self._ok(res)

    def _handle_batch_memory(self, batch_id: str):
        from .. import memory as memory_mod

        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                return self._ok(memory_mod.apply_memory_to_batch(con, self._root(), batch_id))
            finally:
                con.close()

    def _handle_memory_rebuild(self, body: dict):
        """全库重建 pending 记录的纠错记忆候选（记忆修正/隔离后清掉过期候选）。"""
        from .. import memory as memory_mod

        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                return self._ok(memory_mod.rebuild_memory_candidates(con, self._root()))
            finally:
                con.close()

    def _handle_memory_export(self, body: dict):
        from .. import memory as memory_mod

        out_dir = self._root() / "runs" / "paddle_rec_dataset"
        con = _open_read(self._store())
        try:
            return self._ok(memory_mod.export_paddle_rec(con, self._root(), out_dir))
        finally:
            con.close()

    def _handle_dict_confirm(self, body: dict):
        candidate_id = body.get("candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "candidate_id 必须是非空字符串", {"path": "candidate_id"})
        truth = body.get("truth")
        if truth is not None and not isinstance(truth, str):
            raise FeedbackError("VALIDATION_ERROR", "truth 必须是字符串", {"path": "truth"})
        reviewer = body.get("reviewer") or "webui"
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                result = dict_csv.confirm_candidate(
                    con, self._root(), candidate_id,
                    truth=(truth.strip() if isinstance(truth, str) else None),
                    reviewer=reviewer,
                )
            finally:
                con.close()
        self._ok(result)

    def _handle_dict_add(self, body: dict):
        ocr_raw = body.get("ocr_raw")
        truth = body.get("truth")
        field_name = body.get("field_name")
        if not isinstance(ocr_raw, str) or not ocr_raw.strip():
            raise FeedbackError("VALIDATION_ERROR", "ocr_raw 必须是非空字符串", {"path": "ocr_raw"})
        if not isinstance(truth, str) or not truth.strip():
            raise FeedbackError("VALIDATION_ERROR", "truth 必须是非空字符串", {"path": "truth"})
        if not isinstance(field_name, str) or not field_name.strip():
            raise FeedbackError("VALIDATION_ERROR", "field_name 必须是非空字符串", {"path": "field_name"})
        if field_name.strip() == "加工要求":
            if dict_csv.is_ambiguous_requirement_ocr(ocr_raw):
                raise FeedbackError("VALIDATION_ERROR", "加工要求的 OCR 串含数字属于歧义字形，禁止建立全局映射", {"path": "ocr_raw"})
            if not dict_csv.is_valid_requirement_value(truth):
                raise FeedbackError("VALIDATION_ERROR", "加工要求真值必须是英文大写缩写（可带颜色/膜色标注），不能含数字", {"path": "truth"})
        note = body.get("note") if isinstance(body.get("note"), str) else ""
        reviewer = body.get("reviewer") or "webui"
        diameter_flag = bool(body.get("diameter_flag"))
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                result = dict_csv.add_dict_candidate(
                    con, self._root(), ocr_raw, truth, field_name,
                    note=note, reviewer=reviewer, diameter_flag=diameter_flag,
                    allow_new_value=bool(body.get("allow_new_value")),
                )
            finally:
                con.close()
        self._ok(result)

    def _handle_dict_delete(self, body: dict):
        candidate_id = body.get("candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "candidate_id 必须是非空字符串", {"path": "candidate_id"})
        reason = body.get("reason") if isinstance(body.get("reason"), str) else ""
        reviewer = body.get("reviewer") or "webui"
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                result = dict_csv.delete_dict_candidate(
                    con, self._root(), candidate_id, reviewer=reviewer, reason=reason
                )
            finally:
                con.close()
        self._ok(result)

    def _handle_dict_approve(self, body: dict):
        candidate_id = body.get("candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "candidate_id 必须是非空字符串", {"path": "candidate_id"})
        reviewer = body.get("reviewer") or "webui"
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                result = dict_csv.approve_candidate(con, self._root(), candidate_id, reviewer=reviewer)
            finally:
                con.close()
        self._ok(result)

    def _handle_dict_reject(self, body: dict):
        candidate_id = body.get("candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "candidate_id 必须是非空字符串", {"path": "candidate_id"})
        reviewer = body.get("reviewer") or "webui"
        reason = body.get("reason") or ""
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                result = dict_csv.reject_candidate(con, candidate_id, reviewer=reviewer, reason=reason)
            finally:
                con.close()
        self._ok(result)

    def _handle_dict_check(self, body: dict):
        candidate_id = body.get("candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "candidate_id 必须是非空字符串", {"path": "candidate_id"})
        con = _open_read(self._store())
        try:
            result = dict_csv.check_candidate(con, self._root(), candidate_id)
        finally:
            con.close()
        self._ok(result)

    def _handle_dict_mark_ambiguous(self, body: dict):
        candidate_id = body.get("candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise FeedbackError("VALIDATION_ERROR", "candidate_id 必须是非空字符串", {"path": "candidate_id"})
        reviewer = body.get("reviewer") or "webui"
        with _WRITE_LOCK:
            con = _open_write(self._store())
            try:
                result = dict_csv.mark_ambiguous_to_pending_judgement(con, self._root(), candidate_id, reviewer=reviewer)
            finally:
                con.close()
        self._ok(result)


# ---------------------------------------------------------------------------
# server / CLI
# ---------------------------------------------------------------------------
class FeedbackWebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, root: Path, store: Path, *, geometry=None, corpus=None):
        self.root = root
        self.store = store
        self.geometry = geometry or GeometryProvider(root)
        self.corpus = corpus or CorpusRecorder(root)
        super().__init__(addr, FeedbackWebHandler)


def create_server(
    root: Path,
    store: Path,
    *,
    port: int = DEFAULT_PORT,
    host: str = HOST,
    geometry=None,
    corpus=None,
) -> FeedbackWebServer:
    if host != HOST:
        raise ValueError("WebUI 仅允许绑定 127.0.0.1（本机单用户，无鉴权）")
    return FeedbackWebServer((host, int(port)), Path(root).resolve(), Path(store).resolve(), geometry=geometry, corpus=corpus)


def _resolve_root_lenient(raw: str | None) -> Path:
    """Accept --root <project root> or any directory inside it (e.g. --root ..)."""
    if not raw:
        return resolve_project_root(None)
    p = Path(raw).expanduser().resolve()
    try:
        return resolve_project_root(str(p))
    except FeedbackError:
        for cand in (p, *p.parents):
            if (cand / ROOT_MARKER).is_file():
                return cand
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="feedback-webui",
        description="OCR-HC 人工核对 WebUI（仅绑定 127.0.0.1，本机单用户，无鉴权）",
    )
    parser.add_argument("--root", default=None, help="项目根目录（含 production/加硬表识别/scripts/recognize.py）")
    parser.add_argument("--store", default=None, help="存储目录（默认 <root>/experiments/ocr_feedback/store）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"监听端口（默认 {DEFAULT_PORT}）")
    args = parser.parse_args(argv)
    try:
        root = _resolve_root_lenient(args.root)
        store = resolve_store_root(root, args.store)
        train_jobs.restore_schedules(root)
        server = create_server(root, store, port=args.port)
    except FeedbackError as err:
        sys.stderr.write(f"启动失败：{err.code}: {err.message}\n")
        return err.exit_code
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"启动失败：{exc}\n")
        return 1
    host, port = server.server_address[:2]
    print(f"OCR-HC 人工核对 WebUI: http://{host}:{port}/", flush=True)
    print("仅限本机使用（127.0.0.1、无鉴权）；Ctrl+C 停止", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
