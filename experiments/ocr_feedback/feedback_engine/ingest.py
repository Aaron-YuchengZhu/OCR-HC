"""ocr_evidence/v1 validation and idempotent ingest (T1 §5.2, §6, §7)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path

from .db import now_iso, transaction
from .errors import FeedbackError
from .paths import resolve_under_root

EVIDENCE_SCHEMA = "ocr_evidence/v1"
IMAGE_KINDS = {"hard", "daily", "summary", "unknown"}
FIELD_TYPES = {"number", "text", "header", "derived"}
VIEWS_SOURCES = {"adapter", "baseline", "unavailable"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


# ---------------------------------------------------------------------------
# canonical hashing
# ---------------------------------------------------------------------------
def canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def batch_id_for(evidence_sha256: str) -> str:
    return "b_" + evidence_sha256[:16]


def image_id_for(batch_id: str, rel_path: str) -> str:
    return "img_" + sha256_text(f"{batch_id}|{rel_path}")[:16]


def record_id_for(batch_id: str, image_id: str, grid_row: int, grid_col: int, field_name: str) -> str:
    return "rr_" + sha256_text(f"{batch_id}|{image_id}|{grid_row}|{grid_col}|{field_name}")[:16]


def content_sha256_for(record_canonical: dict) -> str:
    return sha256_text(canonical_json(record_canonical))


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------
def _bad(path: str, message: str, **details) -> FeedbackError:
    return FeedbackError("VALIDATION_ERROR", f"{path}: {message}", {"path": path, **details})


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _as_optional_text(v, path: str, required: bool = False) -> str | None:
    if v is None:
        if required:
            raise _bad(path, "必须是字符串")
        return None
    if not isinstance(v, str):
        raise _bad(path, "必须是字符串或 null", got=type(v).__name__)
    return v


def _as_str(v, path: str) -> str:
    if not isinstance(v, str):
        raise _bad(path, "必须是字符串", got=type(v).__name__)
    return v


def _coerce_candidate_value(v, path: str) -> str:
    if isinstance(v, str):
        return v
    if _is_num(v):
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return str(v)
    raise _bad(path, "suggested_candidates[].value 必须是字符串或数字")


def _normalize_images(raw_images) -> list[dict]:
    if not isinstance(raw_images, list) or len(raw_images) == 0:
        raise _bad("images", "必须是非空数组")
    out: list[dict] = []
    seen: set[str] = set()
    for i, item in enumerate(raw_images):
        p = f"images[{i}]"
        if not isinstance(item, dict):
            raise _bad(p, "必须是对象")
        if "rel_path" not in item:
            raise _bad(p + ".rel_path", "缺少字段")
        # normalize_rel_path raises PATH_OUTSIDE_ROOT on unsafe paths; the
        # project-root containment check happens in validate_evidence.
        from .paths import normalize_rel_path

        norm = normalize_rel_path(item["rel_path"], p + ".rel_path")
        if norm in seen:
            raise _bad(p + ".rel_path", f"重复的图片路径：{norm}")
        seen.add(norm)

        sha = item.get("sha256")
        if not isinstance(sha, str) or not SHA256_RE.match(sha.lower()):
            raise _bad(p + ".sha256", "必须是 64 位十六进制 sha256")
        sha = sha.lower()

        width = item.get("width")
        height = item.get("height")
        if width is not None and (not _is_int(width) or width < 0):
            raise _bad(p + ".width", "必须是非负整数或 null")
        if height is not None and (not _is_int(height) or height < 0):
            raise _bad(p + ".height", "必须是非负整数或 null")

        kind = item.get("kind", "unknown")
        if kind not in IMAGE_KINDS:
            raise _bad(p + ".kind", f"必须是 {sorted(IMAGE_KINDS)} 之一", got=kind)

        out.append({"rel_path": norm, "sha256": sha, "width": width, "height": height, "kind": kind})
    return out


def _normalize_views(raw_views, path: str):
    if raw_views is None:
        return None
    if not isinstance(raw_views, list):
        raise _bad(path, "必须是数组或 null")
    if len(raw_views) == 0:
        return None
    out = []
    for j, v in enumerate(raw_views):
        vp = f"{path}[{j}]"
        if not isinstance(v, dict):
            raise _bad(vp, "必须是对象")
        view = _as_str(v.get("view"), vp + ".view")
        text = _as_str(v.get("text"), vp + ".text")
        num = v.get("num")
        if num is not None and not _is_num(num):
            raise _bad(vp + ".num", "必须是数字或 null")
        conf = v.get("conf")
        if conf is not None and (not _is_num(conf) or conf < 0 or conf > 1):
            raise _bad(vp + ".conf", "必须在 [0,1] 内或为 null")
        source = v.get("source", "normal")
        source = _as_str(source, vp + ".source")
        out.append({"view": view, "text": text, "num": num, "conf": conf, "source": source})
    return out


def _normalize_flags(raw_flags, path: str) -> list[dict]:
    if raw_flags is None:
        return []
    if not isinstance(raw_flags, list):
        raise _bad(path, "必须是数组")
    out = []
    for j, f in enumerate(raw_flags):
        fp = f"{path}[{j}]"
        if not isinstance(f, dict):
            raise _bad(fp, "必须是对象")
        code = _as_str(f.get("code"), fp + ".code")
        message = _as_str(f.get("message", ""), fp + ".message")
        detail = f.get("detail", {})
        if detail is None:
            detail = {}
        if not isinstance(detail, dict):
            raise _bad(fp + ".detail", "必须是对象")
        out.append({"code": code, "message": message, "detail": detail})
    return out


def _normalize_suggested(raw_sugg, path: str) -> list[dict]:
    if raw_sugg is None:
        return []
    if not isinstance(raw_sugg, list):
        raise _bad(path, "必须是数组")
    out = []
    for j, s in enumerate(raw_sugg):
        sp = f"{path}[{j}]"
        if not isinstance(s, dict):
            raise _bad(sp, "必须是对象")
        if "value" not in s or s["value"] is None:
            raise _bad(sp + ".value", "缺少候选值")
        value = _coerce_candidate_value(s["value"], sp + ".value")
        reason = _as_str(s.get("reason", ""), sp + ".reason")
        source = _as_str(s.get("source", "pending_rule"), sp + ".source")
        out.append({"value": value, "reason": reason, "source": source})
    return out


def validate_evidence(ev, project_root: Path) -> dict:
    """Validate an ocr_evidence/v1 object and return the normalized payload.

    Raises VALIDATION_ERROR (exit 4) or PATH_OUTSIDE_ROOT (exit 5).
    """
    if not isinstance(ev, dict):
        raise _bad("$", "evidence 必须是 JSON 对象")
    if ev.get("schema") != EVIDENCE_SCHEMA:
        raise _bad("schema", f"必须为 {EVIDENCE_SCHEMA!r}", got=ev.get("schema"))

    for key in ("source_dir", "output_dir"):
        val = ev.get(key)
        if not isinstance(val, str) or val.strip() == "":
            raise _bad(key, "必须是非空字符串（项目相对路径）")
        from .paths import normalize_rel_path

        normalize_rel_path(val, key)

    recognize_sha = ev.get("recognize_sha256")
    if recognize_sha is not None:
        if not isinstance(recognize_sha, str) or not SHA256_RE.match(recognize_sha.lower()):
            raise _bad("recognize_sha256", "必须是 64 位十六进制 sha256 或 null")
        recognize_sha = recognize_sha.lower()

    ocr_engine = _as_optional_text(ev.get("ocr_engine"), "ocr_engine")
    note = _as_optional_text(ev.get("note"), "note")

    images = _normalize_images(ev.get("images"))
    # Full containment check now that we have the real root.
    image_by_path: dict[str, dict] = {}
    for img in images:
        norm, abs_path = resolve_under_root(project_root, img["rel_path"], "images[].rel_path")
        img["rel_path"] = norm
        image_by_path[norm] = img

    raw_records = ev.get("records")
    if not isinstance(raw_records, list):
        raise _bad("records", "必须是数组")

    records: list[dict] = []
    record_by_identity: dict[tuple, dict] = {}
    for i, r in enumerate(raw_records):
        rp = f"records[{i}]"
        if not isinstance(r, dict):
            raise _bad(rp, "必须是对象")

        image_rel = r.get("image_rel_path")
        if not isinstance(image_rel, str):
            raise _bad(rp + ".image_rel_path", "必须是字符串")
        from .paths import normalize_rel_path

        image_rel = normalize_rel_path(image_rel, rp + ".image_rel_path")
        if image_rel not in image_by_path:
            raise _bad(rp + ".image_rel_path", "未在 images[] 中声明", image_rel_path=image_rel)

        grid_row = r.get("grid_row")
        grid_col = r.get("grid_col")
        if not _is_int(grid_row) or grid_row < 0:
            raise _bad(rp + ".grid_row", "必须是非负整数")
        if not _is_int(grid_col) or grid_col < 0:
            raise _bad(rp + ".grid_col", "必须是非负整数")

        field_name = r.get("field_name")
        if not isinstance(field_name, str) or field_name.strip() == "":
            raise _bad(rp + ".field_name", "必须是非空字符串")

        field_type = r.get("field_type")
        if field_type not in FIELD_TYPES:
            raise _bad(rp + ".field_type", f"必须是 {sorted(FIELD_TYPES)} 之一", got=field_type)

        if "raw_ocr" not in r:
            raise _bad(rp + ".raw_ocr", "缺少字段")
        raw_ocr = _as_str(r.get("raw_ocr"), rp + ".raw_ocr")
        original_value = _as_optional_text(r.get("original_value"), rp + ".original_value")
        rule_value = _as_optional_text(r.get("rule_value"), rp + ".rule_value")

        confidence = r.get("confidence")
        if confidence is not None:
            if not _is_num(confidence) or confidence < 0 or confidence > 1:
                raise _bad(rp + ".confidence", "必须在 [0,1] 内或为 null")

        agree_raw = r.get("agree")
        if agree_raw is None:
            agree = None
        elif isinstance(agree_raw, bool):
            agree = 1 if agree_raw else 0
        elif _is_int(agree_raw) and agree_raw in (0, 1):
            agree = agree_raw
        else:
            raise _bad(rp + ".agree", "必须是 0/1、布尔值或 null")

        views = _normalize_views(r.get("views"), rp + ".views")
        views_source = r.get("views_source")
        if views is None:
            if views_source is None:
                views_source = "unavailable"
            elif views_source not in VIEWS_SOURCES:
                raise _bad(rp + ".views_source", f"必须是 {sorted(VIEWS_SOURCES)} 之一", got=views_source)
        else:
            if views_source is None:
                raise _bad(rp + ".views_source", "views 存在时必须显式给出 adapter 或 baseline")
            if views_source not in ("adapter", "baseline"):
                raise _bad(rp + ".views_source", "views 存在时必须是 adapter 或 baseline", got=views_source)

        flags = _normalize_flags(r.get("business_rule_flags"), rp + ".business_rule_flags")
        suggested = _normalize_suggested(r.get("suggested_candidates"), rp + ".suggested_candidates")

        # 提取期真实格坐标：非身份字段，不进 content_sha256，保持旧证据幂等
        bbox = r.get("bbox")
        if bbox is not None:
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4 or not all(_is_num(v) for v in bbox):
                raise _bad(rp + ".bbox", "必须是 4 个数字 [x0,y0,x1,y1]")
            bbox = [int(round(float(v))) for v in bbox]

        canonical_record = {
            "image_rel_path": image_rel,
            "grid_row": grid_row,
            "grid_col": grid_col,
            "field_name": field_name,
            "field_type": field_type,
            "raw_ocr": raw_ocr,
            "original_value": original_value,
            "rule_value": rule_value,
            "confidence": None if confidence is None else float(confidence),
            "agree": agree,
            "views": views,
            "views_source": views_source,
            "business_rule_flags": flags,
            "suggested_candidates": suggested,
        }
        identity = (image_rel, grid_row, grid_col, field_name)
        content_sha = content_sha256_for(canonical_record)
        prev = record_by_identity.get(identity)
        if prev is not None:
            if prev["content_sha256"] != content_sha:
                raise FeedbackError(
                    "RECORD_PAYLOAD_CONFLICT",
                    f"同一记录身份出现不同载荷：{field_name} @ ({grid_row},{grid_col}) {image_rel}",
                    {
                        "identity": {
                            "image_rel_path": image_rel,
                            "grid_row": grid_row,
                            "grid_col": grid_col,
                            "field_name": field_name,
                        },
                        "existing_sha256": prev["content_sha256"],
                        "incoming_sha256": content_sha,
                    },
                )
            continue  # identical duplicate inside one evidence: dedupe
        rec = {
            "identity": identity,
            "canonical": canonical_record,
            "content_sha256": content_sha,
            "bbox": bbox,
        }
        record_by_identity[identity] = rec
        records.append(rec)

    return {
        "source_dir": ev["source_dir"],
        "output_dir": ev["output_dir"],
        "recognize_sha256": recognize_sha,
        "ocr_engine": ocr_engine,
        "note": note,
        "images": images,
        "records": records,
        "year": None,
    }


# ---------------------------------------------------------------------------
# image inspection
# ---------------------------------------------------------------------------
def inspect_image(
    project_root: Path,
    rel_path: str,
    expected_sha256: str | None = None,
    verify_sha256: bool = True,
    width: int | None = None,
    height: int | None = None,
) -> dict:
    """Check whether an image exists; only hash it when verify_sha256 is on (T1 §5.5)."""
    norm, abs_path = resolve_under_root(project_root, rel_path, "image_rel_path")
    exists = abs_path.is_file()
    actual_sha = None
    size = None
    if exists:
        try:
            size = abs_path.stat().st_size
            if verify_sha256:
                actual_sha = sha256_file(abs_path)
        except OSError:
            exists = False
            actual_sha = None
    sha_ok = None
    if verify_sha256 and expected_sha256 is not None and exists:
        sha_ok = actual_sha == expected_sha256.lower()
    return {
        "path": norm,
        "absolute_path": str(abs_path),
        "exists": exists,
        "width": width,
        "height": height,
        "sha256": actual_sha,
        "expected_sha256": expected_sha256,
        "sha256_ok": sha_ok,
        "size": size,
    }


def image_warnings(project_root: Path, rows) -> list[dict]:
    """Warnings for missing/changed images; never blocks a write (T1 §5.5)."""
    warnings = []
    seen: set[str] = set()
    for row in rows:
        rel = row["image_path"]
        if rel in seen:
            continue
        seen.add(rel)
        keys = row.keys()
        expected_sha = row["sha256"] if "sha256" in keys else row["image_sha256"]
        info = inspect_image(project_root, rel, expected_sha)
        if not info["exists"]:
            warnings.append(
                {
                    "code": "IMAGE_NOT_FOUND",
                    "message": f"图片文件不存在：{rel}（已解析：{info['absolute_path']}）",
                    "image_path": rel,
                }
            )
        elif info["sha256_ok"] is False:
            warnings.append(
                {
                    "code": "IMAGE_CHANGED",
                    "message": f"图片内容哈希不一致：{rel}（expected={info['expected_sha256']}, actual={info['sha256']}）",
                    "image_path": rel,
                    "expected_sha256": info["expected_sha256"],
                    "actual_sha256": info["sha256"],
                }
            )
    return warnings


# ---------------------------------------------------------------------------
# ingest
# ---------------------------------------------------------------------------
def _write_event(con, record_id: str, event_type: str, payload: dict, actor: str, at: str) -> None:
    con.execute(
        "INSERT INTO review_events(record_id, event_type, payload, actor, at) VALUES (?,?,?,?,?)",
        (record_id, event_type, canonical_json(payload), actor, at),
    )


def _status_counts_for_batch(con, batch_id: str) -> dict:
    rows = con.execute(
        "SELECT review_status, COUNT(*) AS n FROM review_records WHERE batch_id = ? GROUP BY review_status",
        (batch_id,),
    ).fetchall()
    counts = {k: 0 for k in ("pending", "confirmed", "corrected", "keep_original", "rejected", "cancelled")}
    for row in rows:
        counts[row["review_status"]] = row["n"]
    return counts


def ingest_evidence(con: sqlite3.Connection, project_root: Path, evidence, source_label: str = "-") -> dict:
    """Validate and idempotently persist an ocr_evidence/v1 object."""
    norm = validate_evidence(evidence, project_root)
    evidence_sha = sha256_text(canonical_json(evidence))
    batch_id = batch_id_for(evidence_sha)
    now = now_iso()

    n_created = 0
    n_existing = 0
    unique_records = norm["records"]

    # 坐标权威闸门：WebUI 上传/重识别必须携带提取期真实 bbox；
    # 同时校验所有 bbox 不得越出对应图片像素范围，从源头杜绝错位坐标入库。
    img_dims = {i["rel_path"]: (i.get("width"), i.get("height")) for i in norm["images"]}
    for r in unique_records:
        bbox = r.get("bbox")
        if bbox is None:
            if source_label in ("webui_upload", "webui_reocr"):
                raise FeedbackError(
                    "BBOX_REQUIRED",
                    f"WebUI 入库记录缺少提取期真实 bbox：{r.get('image_rel_path')} {r.get('field_name')}（拒绝使用网格推算兜底）",
                    {"image": r.get("image_rel_path"), "field": r.get("field_name")},
                )
            continue
        x0, y0, x1, y1 = bbox
        w, h = img_dims.get(r.get("image_rel_path"), (None, None))
        if x1 - x0 < 8 or y1 - y0 < 8 or x0 < 0 or y0 < 0 or (w and x1 > w) or (h and y1 > h):
            raise FeedbackError(
                "BBOX_INVALID",
                f"记录 bbox 非法或越界：{r.get('image_rel_path')} {r.get('field_name')} bbox={bbox} image={w}x{h}",
                {"image": r.get("image_rel_path"), "bbox": bbox, "width": w, "height": h},
            )

    try:
        with transaction(con):
            batch_row = con.execute(
                "SELECT batch_id, evidence_sha256 FROM batches WHERE evidence_sha256 = ?", (evidence_sha,)
            ).fetchone()
            batch_created = batch_row is None
            if batch_created:
                clash = con.execute("SELECT evidence_sha256 FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
                if clash is not None:
                    raise FeedbackError(
                        "RECORD_PAYLOAD_CONFLICT",
                        f"batch_id 冲突但 evidence_sha256 不同：{batch_id}",
                        {"batch_id": batch_id, "existing_evidence_sha256": clash["evidence_sha256"], "incoming": evidence_sha},
                    )
                con.execute(
                    """INSERT INTO batches(batch_id, evidence_sha256, source_dir, output_dir, recognize_sha256,
                                           ocr_engine, evidence_schema, created_at, note)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        batch_id,
                        evidence_sha,
                        norm["source_dir"],
                        norm["output_dir"],
                        norm["recognize_sha256"],
                        norm["ocr_engine"],
                        EVIDENCE_SCHEMA,
                        now,
                        norm["note"],
                    ),
                )
                for img in norm["images"]:
                    con.execute(
                        """INSERT INTO images(image_id, batch_id, rel_path, sha256, width, height, kind)
                           VALUES (?,?,?,?,?,?,?)""",
                        (
                            image_id_for(batch_id, img["rel_path"]),
                            batch_id,
                            img["rel_path"],
                            img["sha256"],
                            img["width"],
                            img["height"],
                            img["kind"],
                        ),
                    )
            else:
                if batch_row["batch_id"] != batch_id:
                    raise FeedbackError(
                        "INTERNAL",
                        "batches 表中 evidence_sha256 与 batch_id 不一致",
                        {"batch_id": batch_row["batch_id"], "evidence_sha256": evidence_sha},
                    )

            image_rows = {
                row["rel_path"]: row
                for row in con.execute("SELECT * FROM images WHERE batch_id = ?", (batch_id,)).fetchall()
            }

            for rec in unique_records:
                canon = rec["canonical"]
                image_rel = canon["image_rel_path"]
                image_id = image_rows[image_rel]["image_id"]
                record_id = record_id_for(batch_id, image_id, canon["grid_row"], canon["grid_col"], canon["field_name"])
                existing = con.execute(
                    "SELECT record_id, content_sha256 FROM review_records WHERE record_id = ?", (record_id,)
                ).fetchone()
                if existing is not None:
                    if existing["content_sha256"] != rec["content_sha256"]:
                        raise FeedbackError(
                            "RECORD_PAYLOAD_CONFLICT",
                            f"记录 {record_id} 已存在且载荷不同，拒绝覆盖",
                            {
                                "record_id": record_id,
                                "batch_id": batch_id,
                                "existing_sha256": existing["content_sha256"],
                                "incoming_sha256": rec["content_sha256"],
                            },
                        )
                    n_existing += 1
                    continue

                final_value = canon["rule_value"] if canon["rule_value"] is not None else canon["original_value"]
                views_json = None if canon["views"] is None else canonical_json(canon["views"])
                con.execute(
                    """INSERT INTO review_records(
                           record_id, batch_id, image_id, image_path, crop_path,
                           grid_row, grid_col, bbox, field_name, field_type,
                           raw_ocr, original_value, rule_value, final_value,
                           human_corrected_value, confidence, agree,
                           six_view_candidates, views_source,
                           business_rule_flags, suggested_candidates,
                           review_status, correction_type, reviewer,
                           created_at, reviewed_at, decision_seq, content_sha256)
                       VALUES (?,?,?,?,?,?,?, ?,?,?,?,?,?,?, ?,?,?,?,?,?,?, ?,?,?,?,?,?,?)""",
                    (
                        record_id,
                        batch_id,
                        image_id,
                        image_rel,
                        None,
                        canon["grid_row"],
                        canon["grid_col"],
                        None if rec.get("bbox") is None else canonical_json(rec["bbox"]),
                        canon["field_name"],
                        canon["field_type"],
                        canon["raw_ocr"],
                        canon["original_value"],
                        canon["rule_value"],
                        final_value,
                        None,
                        canon["confidence"],
                        canon["agree"],
                        views_json,
                        canon["views_source"],
                        canonical_json(canon["business_rule_flags"]),
                        canonical_json(canon["suggested_candidates"]),
                        "pending",
                        "none",
                        None,
                        now,
                        None,
                        0,
                        rec["content_sha256"],
                    ),
                )
                _write_event(
                    con,
                    record_id,
                    "created",
                    {
                        "batch_id": batch_id,
                        "image_path": image_rel,
                        "grid_row": canon["grid_row"],
                        "grid_col": canon["grid_col"],
                        "field_name": canon["field_name"],
                        "source": source_label,
                    },
                    "engine:ingest",
                    now,
                )
                n_created += 1
    except FeedbackError:
        raise
    except sqlite3.Error as exc:
        raise FeedbackError("DB_ERROR", f"ingest 写入失败：{exc}", {"sqlite_error": str(exc)}) from exc

    status_counts = _status_counts_for_batch(con, batch_id)
    try:
        warnings = image_warnings(
            project_root,
            [{"image_path": img["rel_path"], "sha256": img["sha256"]} for img in norm["images"]],
        )
    except Exception:  # noqa: BLE001 - warnings are best-effort, never block a committed ingest
        warnings = []

    stats = {
        "records_created": n_created,
        "records_existing": n_existing,
        "images_created": len(norm["images"]) if batch_created else 0,
        "pending": status_counts.get("pending", 0),
    }
    return {
        "batch_id": batch_id,
        "evidence_sha256": evidence_sha,
        "source": source_label,
        "evidence_schema": EVIDENCE_SCHEMA,
        "batch_created": batch_created,
        "idempotent": not batch_created,
        "images": len(norm["images"]),
        "records_total": len(unique_records),
        "stats": stats,
        "records_created": n_created,
        "records_existing": n_existing,
        "status_counts": status_counts,
        "pending": stats["pending"],
        "warnings": warnings,
    }
