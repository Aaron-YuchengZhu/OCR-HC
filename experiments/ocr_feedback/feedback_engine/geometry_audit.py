"""格坐标权威性与一致性自检。

核心原则：**review_records.bbox 是唯一权威坐标源**。
`grid_row` 是「保留行号」（recognize.py 跳过表头/噪点带后重排的序号），
与网格带号 (band) 不是一一对应，因此任何按 grid_row 反推网格带号的
兜底算法都可能整行错位，不能作为静默真相。

本模块提供：
- ``parse_recorded_bbox``：严格解析并校验 bbox 是否在图像范围内；
- ``check_batch``：用生产识别器的 cell_text 重跑 bbox 内区域，与 raw_ocr 比对，
  量化检出「文字与裁图对不上」的记录。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .errors import FeedbackError


def parse_recorded_bbox(raw, width: int | None = None, height: int | None = None) -> tuple[list[int] | None, str | None]:
    """返回 (bbox, error_code)。任何非法/越界坐标都显式报错，绝不静默推算。"""
    if raw is None:
        return None, "BBOX_MISSING"
    try:
        arr = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(arr, (list, tuple)) or len(arr) != 4:
            return None, "BBOX_INVALID"
        bbox = [int(round(float(v))) for v in arr]
    except (TypeError, ValueError):
        return None, "BBOX_INVALID"
    x0, y0, x1, y1 = bbox
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None, "BBOX_TOO_SMALL"
    if x0 < 0 or y0 < 0:
        return None, "BBOX_NEGATIVE"
    if width and x1 > width:
        return None, "BBOX_OUT_OF_WIDTH"
    if height and y1 > height:
        return None, "BBOX_OUT_OF_HEIGHT"
    return bbox, None


def _norm_cmp(text: str, field_type: str, mod) -> str:
    s = str(text or "").strip().lower()
    if field_type == "number":
        try:
            n = mod.parse_number(s)
            if n is not None:
                return f"num:{n}"
        except Exception:  # noqa: BLE001 - 比较失败退化为字符串
            pass
    return "str:" + "".join(s.split())


def check_batch(
    con: sqlite3.Connection,
    root: Path,
    batch_id: str,
    *,
    limit: int | None = None,
    progress=None,
) -> dict:
    """逐格重跑 bbox 内 OCR，与入库 raw_ocr 比对；返回汇总与不一致明细。"""
    from evidence.ocr_adapter import load_recognize_module  # noqa: PLC0415

    row = con.execute("SELECT 1 FROM batches WHERE batch_id = ? AND deleted_at IS NULL", (batch_id,)).fetchone()
    if row is None:
        raise FeedbackError("BATCH_NOT_FOUND", f"批次不存在或已删除：{batch_id}", {"batch_id": batch_id})
    rows = con.execute(
        """SELECT r.record_id, r.image_path, r.bbox, r.grid_row, r.grid_col,
                  r.field_name, r.field_type, r.raw_ocr, r.confidence,
                  i.width, i.height
           FROM review_records r JOIN images i ON i.image_id = r.image_id
           WHERE r.batch_id = ?
           ORDER BY r.image_path, r.grid_row, r.grid_col, r.field_name""",
        (batch_id,),
    ).fetchall()
    if limit is not None:
        rows = rows[: max(1, int(limit))]
    mod = load_recognize_module(root)
    rec = mod.load_rec()
    img_cache: dict[str, object] = {}
    ok = mismatch = unreadable = no_bbox = 0
    bad: list[dict] = []
    for idx, r in enumerate(rows):
        bbox, err = parse_recorded_bbox(r["bbox"], r["width"], r["height"])
        if bbox is None:
            no_bbox += 1
            bad.append({
                "record_id": r["record_id"], "field_name": r["field_name"],
                "grid_row": r["grid_row"], "grid_col": r["grid_col"],
                "raw_ocr": r["raw_ocr"], "check_ocr": None, "bbox": r["bbox"],
                "issue": err,
            })
            continue
        if r["image_path"] not in img_cache:
            img = mod.imread_u(str(root / r["image_path"]))
            img_cache[r["image_path"]] = img
        img = img_cache[r["image_path"]]
        if img is None:
            unreadable += 1
            bad.append({
                "record_id": r["record_id"], "field_name": r["field_name"],
                "grid_row": r["grid_row"], "grid_col": r["grid_col"],
                "raw_ocr": r["raw_ocr"], "check_ocr": None, "bbox": bbox,
                "issue": "IMAGE_UNREADABLE",
            })
            continue
        x0, y0, x1, y1 = bbox
        crop = img[y0:y1, x0:x1]
        try:
            text, conf, _agree = mod.cell_text(rec, crop)
        except Exception as exc:  # noqa: BLE001
            unreadable += 1
            bad.append({
                "record_id": r["record_id"], "field_name": r["field_name"],
                "grid_row": r["grid_row"], "grid_col": r["grid_col"],
                "raw_ocr": r["raw_ocr"], "check_ocr": None, "bbox": bbox,
                "issue": f"OCR_ERROR:{type(exc).__name__}",
            })
            continue
        a = _norm_cmp(r["raw_ocr"], r["field_type"], mod)
        b = _norm_cmp(text, r["field_type"], mod)
        if b == "str:" or b == "num:None":
            unreadable += 1
            bad.append({
                "record_id": r["record_id"], "field_name": r["field_name"],
                "grid_row": r["grid_row"], "grid_col": r["grid_col"],
                "raw_ocr": r["raw_ocr"], "check_ocr": text, "bbox": bbox,
                "issue": "CHECK_EMPTY", "confidence": conf,
            })
        elif a == b:
            ok += 1
        else:
            mismatch += 1
            bad.append({
                "record_id": r["record_id"], "field_name": r["field_name"],
                "grid_row": r["grid_row"], "grid_col": r["grid_col"],
                "raw_ocr": r["raw_ocr"], "check_ocr": text, "bbox": bbox,
                "issue": "MISMATCH", "confidence": conf,
            })
        if progress and (idx + 1) % 10 == 0:
            progress(idx + 1, len(rows))
    total = len(rows)
    return {
        "batch_id": batch_id,
        "checked": total,
        "ok": ok,
        "mismatch": mismatch,
        "unreadable": unreadable,
        "no_bbox": no_bbox,
        "match_rate": round(ok / total, 4) if total else None,
        "mismatches": bad[:200],
        "truncated": len(bad) > 200,
    }
