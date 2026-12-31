"""Review queue queries, state machine and decision history (T1 §3.6, §5.5-5.8, §7)."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from .db import now_iso, transaction
from .errors import CODE_EXIT, FeedbackError
from .ingest import inspect_image, image_warnings
from .paths import resolve_under_root

VALID_STATUSES = ("pending", "confirmed", "corrected", "keep_original", "rejected", "cancelled")
DECIDED_STATUSES = ("confirmed", "corrected", "keep_original", "rejected")
TERMINAL_STATUSES = DECIDED_STATUSES + ("cancelled",)
DEFERRED_FILTER = "deferred"
DEFAULT_REVIEWER = "workbuddy:user"
DEFAULT_LIMIT = 50
# 5000：大批次（如 27 页日报表 3589 格）pending 常超 1000，列表被截断会让
# 「待核对」与列表条数对不上（用户 2026-12-31 反馈），上限提到 5000 覆盖全量
MAX_LIMIT = 5000

# 暂存（deferred）判定：记录最近一条 review_events 是 skipped 且未被 release。
# 只追加事件、不改 review_status —— pending 记录可以被"收走"到暂存区，
# 又能在后续真正决策时自动脱离暂存（决策事件 event_id 更大）。
_DEFERRED_PREDICATE = """
EXISTS (
  SELECT 1 FROM review_events e
  WHERE e.record_id = r.record_id
    AND e.event_id = (SELECT MAX(e2.event_id) FROM review_events e2 WHERE e2.record_id = r.record_id)
    AND e.event_type = 'skipped'
    AND e.payload NOT LIKE '%"released"%'
)
"""

_ACTION_ALIASES = {
    "confirm": "confirm",
    "submit": "submit",
    "keep-original": "keep-original",
    "keep_original": "keep-original",
    "reject": "reject",
    "skip": "skip",
    "release": "release",
    "unskip": "release",
    "resume": "release",
    "cancel": "cancel",
}
_STATUS_ALIASES = {"keep-original": "keep_original"}


def resolve_reviewer(reviewer: str | None) -> str:
    """--reviewer > OCR_FEEDBACK_REVIEWER > 'workbuddy:user'."""
    if reviewer is not None:
        value = reviewer.strip()
        if not value:
            raise FeedbackError("VALIDATION_ERROR", "reviewer 不能为空", {"path": "reviewer"})
        return value
    env = os.environ.get("OCR_FEEDBACK_REVIEWER")
    if env is not None and env.strip():
        return env.strip()
    return DEFAULT_REVIEWER


def _parse_json(text, default=None):
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _normalize_action(action: str) -> str:
    if not isinstance(action, str):
        raise FeedbackError("VALIDATION_ERROR", "action 必须是字符串", {"path": "action"})
    key = action.strip().lower()
    if key not in _ACTION_ALIASES:
        raise FeedbackError(
            "VALIDATION_ERROR",
            f"未知 action：{action!r}（允许：{sorted(_ACTION_ALIASES)}）",
            {"path": "action", "got": action},
        )
    return _ACTION_ALIASES[key]


def _parse_status_filter(status: str | list | None) -> tuple[list[str], str | None]:
    """解析状态过滤 → (review_status 列表, deferred 模式)。

    deferred 模式：
      None    —— 不套用暂存语义（all / decided / 显式同时要 pending+deferred）
      'only'  —— 只要已暂存的 pending 记录（暂存区视图）
      'exclude'—— 排除已暂存的 pending 记录（默认 pending 工作视图）
    """
    if status is None:
        return ["pending"], "exclude"
    if isinstance(status, str):
        raw_items = [s.strip().lower() for s in status.split(",")]
    else:
        raw_items = [str(s).strip().lower() for s in status]
    raw_items = [s for s in raw_items if s != ""]
    if not raw_items:
        raise FeedbackError("VALIDATION_ERROR", "status 过滤不能为空", {"path": "status"})
    out: list[str] = []
    want_deferred = False
    explicit_pending = False
    for item in raw_items:
        item = _STATUS_ALIASES.get(item, item)
        if item == "all":
            return list(VALID_STATUSES), None
        if item == "decided":
            for s in DECIDED_STATUSES:
                if s not in out:
                    out.append(s)
            continue
        if item == DEFERRED_FILTER:
            want_deferred = True
            continue
        if item not in VALID_STATUSES:
            raise FeedbackError(
                "USAGE",
                f"未知 review_status：{item!r}（允许 all/decided/deferred 或 {list(VALID_STATUSES)}）",
                {"path": "status", "got": item},
            )
        if item == "pending":
            explicit_pending = True
        if item not in out:
            out.append(item)
    if not out and not want_deferred:
        raise FeedbackError("VALIDATION_ERROR", "status 过滤不能为空", {"path": "status"})
    if want_deferred and "pending" not in out:
        out.append("pending")
    if want_deferred and explicit_pending:
        mode = None  # 同时要 pending + deferred → 不过滤暂存
    elif want_deferred:
        mode = "only"
    elif out == ["pending"]:
        mode = "exclude"
    else:
        mode = None
    return out, mode


# ---------------------------------------------------------------------------
# row helpers
# ---------------------------------------------------------------------------
def _fetch_record_row(con: sqlite3.Connection, record_id: str) -> sqlite3.Row:
    row = con.execute(
        """SELECT r.*, i.sha256 AS image_sha256, i.width AS image_width, i.height AS image_height
           FROM review_records r JOIN images i ON i.image_id = r.image_id
           WHERE r.record_id = ?""",
        (record_id,),
    ).fetchone()
    if row is None:
        raise FeedbackError("RECORD_NOT_FOUND", f"记录不存在：{record_id}", {"record_id": record_id})
    return row


def _image_dict(info: dict) -> dict:
    return {
        "path": info["path"],
        "absolute_path": info["absolute_path"],
        "exists": info["exists"],
        "width": info.get("width"),
        "height": info.get("height"),
        "sha256": info["sha256"],
        "expected_sha256": info["expected_sha256"],
        "sha256_ok": info["sha256_ok"],
    }


def _image_error(info: dict) -> dict | None:
    if not info["exists"]:
        return {"code": "IMAGE_NOT_FOUND", "message": f"图片文件不存在：{info['path']}"}
    if info["sha256_ok"] is False:
        return {"code": "IMAGE_CHANGED", "message": f"图片内容哈希不一致：{info['path']}"}
    return None


def record_to_dict(row: sqlite3.Row, project_root: Path | None = None, image_info: dict | None = None) -> dict:
    d = {
        "record_id": row["record_id"],
        "batch_id": row["batch_id"],
        "image_id": row["image_id"],
        "image_path": row["image_path"],
        "crop_path": row["crop_path"],
        "grid_row": row["grid_row"],
        "grid_col": row["grid_col"],
        # 提取期真实格坐标：必须透传给 WebUI/裁图/重检，避免跳行后按 grid_row 推算整行错位
        "bbox": _parse_json(row["bbox"], None) if "bbox" in row.keys() else None,
        "field_name": row["field_name"],
        "field_type": row["field_type"],
        "raw_ocr": row["raw_ocr"],
        "original_value": row["original_value"],
        "rule_value": row["rule_value"],
        "final_value": row["final_value"],
        "human_corrected_value": row["human_corrected_value"],
        "confidence": row["confidence"],
        "agree": row["agree"],
        "six_view_candidates": _parse_json(row["six_view_candidates"], None),
        "views_source": row["views_source"],
        "crop": {"path": row["crop_path"], "bbox": None},
        "business_rule_flags": _parse_json(row["business_rule_flags"], []),
        "suggested_candidates": _parse_json(row["suggested_candidates"], []),
        "review_status": row["review_status"],
        "correction_type": row["correction_type"],
        "reviewer": row["reviewer"],
        "created_at": row["created_at"],
        "reviewed_at": row["reviewed_at"],
        "decision_seq": row["decision_seq"],
        "content_sha256": row["content_sha256"],
    }
    if project_root is not None:
        info = image_info or inspect_image(
            project_root,
            row["image_path"],
            row["image_sha256"],
            width=row["image_width"],
            height=row["image_height"],
        )
        d["image"] = _image_dict(info)
        d["image_error"] = _image_error(info)
    return d


def _correction_to_dict(row: sqlite3.Row) -> dict:
    return {
        "correction_id": row["correction_id"],
        "record_id": row["record_id"],
        "decision_seq": row["decision_seq"],
        "raw_ocr": row["raw_ocr"],
        "previous_value": row["previous_value"],
        "corrected_value": row["corrected_value"],
        "correction_reason": row["correction_reason"],
        "field_name": row["field_name"],
        "image_path": row["image_path"],
        "crop_path": row["crop_path"],
        "reviewer": row["reviewer"],
        "timestamp": row["timestamp"],
        "approval_status": row["approval_status"],
        "action": row["action"],
        "candidate_source": row["candidate_source"],
        "is_supersede": row["is_supersede"],
    }


def _event_to_dict(row: sqlite3.Row) -> dict:
    return {
        "event_id": row["event_id"],
        "record_id": row["record_id"],
        "event_type": row["event_type"],
        "payload": _parse_json(row["payload"], {}),
        "actor": row["actor"],
        "at": row["at"],
    }


def _require_batch(con: sqlite3.Connection, batch_id: str) -> sqlite3.Row:
    row = con.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
    if row is None:
        raise FeedbackError("BATCH_NOT_FOUND", f"批次不存在：{batch_id}", {"batch_id": batch_id})
    return row


# ---------------------------------------------------------------------------
# read operations
# ---------------------------------------------------------------------------
def list_records(
    con: sqlite3.Connection,
    project_root: Path,
    batch_id: str,
    status: str | list | None = "pending",
    field: str | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    verify_image: bool = False,
) -> dict:
    _require_batch(con, batch_id)
    statuses, deferred_mode = _parse_status_filter(status)
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > MAX_LIMIT:
        raise FeedbackError(
            "VALIDATION_ERROR", f"limit 必须在 1..{MAX_LIMIT} 之间", {"path": "limit", "got": limit}
        )
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise FeedbackError("VALIDATION_ERROR", "offset 必须是非负整数", {"path": "offset", "got": offset})

    where = ["r.batch_id = ?"]
    params: list = [batch_id]
    if field is not None:
        where.append("r.field_name = ?")
        params.append(field)
    base_where = " AND ".join(where)
    # 暂存语义：pending 视图默认排除已暂存；deferred 视图只取已暂存
    list_where = base_where
    list_params = list(params)
    if deferred_mode == "only":
        list_where = f"{base_where} AND {_DEFERRED_PREDICATE}"
    elif deferred_mode == "exclude":
        list_where = f"{base_where} AND NOT {_DEFERRED_PREDICATE}"

    counts = {s: 0 for s in VALID_STATUSES}
    for row in con.execute(
        f"SELECT r.review_status, COUNT(*) AS n FROM review_records r WHERE {base_where} GROUP BY r.review_status",
        params,
    ).fetchall():
        counts[row["review_status"]] = row["n"]

    deferred_count = con.execute(
        f"SELECT COUNT(*) AS n FROM review_records r WHERE r.batch_id = ? AND r.review_status='pending' AND {_DEFERRED_PREDICATE}",
        [batch_id],
    ).fetchone()[0]

    marks = ",".join("?" for _ in statuses)
    total = list(
        con.execute(
            f"SELECT COUNT(*) AS n FROM review_records r WHERE {list_where} AND r.review_status IN ({marks})",
            list_params + statuses,
        ).fetchone()
    )[0]

    rows = con.execute(
        f"""SELECT r.*, i.sha256 AS image_sha256, i.width AS image_width, i.height AS image_height
            FROM review_records r JOIN images i ON i.image_id = r.image_id
            WHERE {list_where}
              AND r.review_status IN ({marks})
            ORDER BY r.image_path, r.grid_row, r.grid_col, r.field_name
            LIMIT ? OFFSET ?""",
        list_params + statuses + [limit, offset],
    ).fetchall()

    image_cache: dict[tuple[str, int | None, int | None], dict] = {}
    items = []
    for row in rows:
        key = (row["image_path"], row["image_width"], row["image_height"])
        if key not in image_cache:
            image_cache[key] = inspect_image(
                project_root,
                row["image_path"],
                row["image_sha256"],
                verify_sha256=verify_image,
                width=row["image_width"],
                height=row["image_height"],
            )
        items.append(record_to_dict(row, project_root, image_cache[key]))

    warnings = []
    for (_path, _w, _h), info in image_cache.items():
        err = _image_error(info)
        if err is not None:
            warnings.append({"code": err["code"], "message": err["message"], "image_path": info["path"]})

    return {
        "batch_id": batch_id,
        "status_filter": statuses,
        "deferred_mode": deferred_mode,
        "field_filter": field,
        "verify_image": verify_image,
        "limit": limit,
        "offset": offset,
        "counts": counts,
        "deferred": deferred_count,
        "pending_work": counts["pending"] - deferred_count,
        "total": total,
        "returned": len(items),
        "items": items,
        "warnings": warnings,
    }


def get_record(
    con: sqlite3.Connection,
    project_root: Path,
    record_id: str,
    allow_changed_image: bool = False,
) -> dict:
    row = _fetch_record_row(con, record_id)
    info = inspect_image(project_root, row["image_path"], row["image_sha256"])
    if not info["exists"]:
        raise FeedbackError(
            "IMAGE_NOT_FOUND",
            f"图片文件不存在：{row['image_path']}（已解析：{info['absolute_path']}）",
            {
                "record_id": record_id,
                "path": row["image_path"],
                "absolute_path": info["absolute_path"],
                "expected_sha256": row["image_sha256"],
            },
        )
    if info["sha256_ok"] is False and not allow_changed_image:
        raise FeedbackError(
            "IMAGE_CHANGED",
            f"图片内容已变化：{row['image_path']}（expected={info['expected_sha256']}，actual={info['sha256']}）",
            {
                "record_id": record_id,
                "path": row["image_path"],
                "expected_sha256": info["expected_sha256"],
                "actual_sha256": info["sha256"],
                "hint": "人工确认图片变更安全后可加 --allow-changed-image 继续读取",
            },
        )
    data = record_to_dict(row, project_root, info)
    if info["sha256_ok"] is False:
        data["warnings"] = [
            {
                "code": "IMAGE_CHANGED",
                "message": f"图片内容哈希不一致：{row['image_path']}",
                "image_path": row["image_path"],
            }
        ]
    return data


def get_history(con: sqlite3.Connection, project_root: Path, record_id: str) -> dict:
    row = _fetch_record_row(con, record_id)
    info = inspect_image(project_root, row["image_path"], row["image_sha256"])
    corrections = [
        _correction_to_dict(r)
        for r in con.execute(
            "SELECT * FROM correction_records WHERE record_id = ? ORDER BY decision_seq", (record_id,)
        ).fetchall()
    ]
    events = [
        _event_to_dict(r)
        for r in con.execute(
            "SELECT * FROM review_events WHERE record_id = ? ORDER BY event_id", (record_id,)
        ).fetchall()
    ]
    return {
        "record": record_to_dict(row, project_root, info),
        "corrections": corrections,
        "events": events,
        "corrections_total": len(corrections),
        "events_total": len(events),
    }


def get_summary(con: sqlite3.Connection, batch_id: str) -> dict:
    _require_batch(con, batch_id)
    counts = {s: 0 for s in VALID_STATUSES}
    for r in con.execute(
        "SELECT review_status, COUNT(*) AS n FROM review_records WHERE batch_id = ? GROUP BY review_status",
        (batch_id,),
    ).fetchall():
        counts[r["review_status"]] = r["n"]

    skipped_events = list(
        con.execute(
            """SELECT COUNT(*) AS n FROM review_events e
               JOIN review_records r ON r.record_id = e.record_id
               WHERE r.batch_id = ? AND e.event_type = 'skipped'""",
            (batch_id,),
        ).fetchone()
    )[0]

    deferred_count = list(
        con.execute(
            f"""SELECT COUNT(*) AS n FROM review_records r
                WHERE r.batch_id = ? AND r.review_status = 'pending' AND {_DEFERRED_PREDICATE}""",
            (batch_id,),
        ).fetchone()
    )[0]

    by_field: dict[str, dict] = {}
    for r in con.execute(
        """SELECT field_name, review_status, COUNT(*) AS n
           FROM review_records WHERE batch_id = ? GROUP BY field_name, review_status""",
        (batch_id,),
    ).fetchall():
        entry = by_field.setdefault(
            r["field_name"], {"total": 0, **{s: 0 for s in VALID_STATUSES}}
        )
        entry[r["review_status"]] = r["n"]
        entry["total"] += r["n"]

    total = sum(counts.values())
    return {
        "batch_id": batch_id,
        "total": total,
        "pending": counts["pending"],
        "deferred": deferred_count,
        "pending_work": counts["pending"] - deferred_count,
        "confirmed": counts["confirmed"],
        "corrected": counts["corrected"],
        "keep_original": counts["keep_original"],
        "rejected": counts["rejected"],
        "cancelled": counts["cancelled"],
        "decided": total - counts["pending"] - counts["cancelled"],
        "skipped_events": skipped_events,
        "by_field": dict(sorted(by_field.items())),
    }


# ---------------------------------------------------------------------------
# write operations (state machine)
# ---------------------------------------------------------------------------
def _event_row(con, record_id: str, event_type: str, payload: dict, actor: str, at: str) -> None:
    con.execute(
        "INSERT INTO review_events(record_id, event_type, payload, actor, at) VALUES (?,?,?,?,?)",
        (record_id, event_type, json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")), actor, at),
    )


def _intended_outcome(row: sqlite3.Row, action: str, value, source: str) -> tuple[str, str | None, str, str]:
    """Return (target_status, target_human_value, correction_type, db_action) for an action."""
    current_final = row["final_value"]
    if action == "confirm":
        return "confirmed", current_final, "none", "confirm"
    if action == "reject":
        return "rejected", None, "none", "reject"
    if action == "keep-original":
        if row["original_value"] is None:
            raise FeedbackError(
                "INVALID_STATE_TRANSITION",
                f"记录 {row['record_id']} 没有 original_value，无法 keep-original",
                {"record_id": row["record_id"]},
            )
        return "keep_original", row["original_value"], "none", "keep_original"
    if action == "submit":
        if value is None:
            raise FeedbackError("VALIDATION_ERROR", "submit 需要 --value", {"path": "value"})
        if not isinstance(value, str):
            raise FeedbackError("VALIDATION_ERROR", "value 必须是字符串", {"path": "value"})
        value = value.strip()
        if value == "":
            raise FeedbackError("VALIDATION_ERROR", "value 不能为空或纯空白", {"path": "value"})
        if value == current_final:
            return "confirmed", current_final, "none", "confirm"
        ctype = "adopt_candidate" if source == "candidate" else "manual_input"
        return "corrected", value, ctype, ctype
    raise FeedbackError("VALIDATION_ERROR", f"不支持的 action：{action}", {"path": "action"})


def _apply_decision(
    con: sqlite3.Connection,
    record_id: str,
    action: str,
    value: str | None,
    reason: str | None,
    source: str,
    candidate_ref: str | None,
    reviewer: str,
    supersede: bool,
) -> dict:
    """Apply one decision inside the caller's transaction. Returns a result dict."""
    row = _fetch_record_row(con, record_id)
    status = row["review_status"]
    now = now_iso()

    # --- skip: 暂存到待定区（不改 review_status，只追加 skipped 事件）---
    if action == "skip":
        if status != "pending":
            raise FeedbackError(
                "INVALID_STATE_TRANSITION",
                f"记录 {record_id} 当前状态为 {status}，只有 pending 可以 skip",
                {"record_id": record_id, "status": status, "action": "skip"},
            )
        payload = {"action": "skip", "review_status": "pending", "deferred": True, "note": reason or "", "decision_seq": row["decision_seq"]}
        _event_row(con, record_id, "skipped", payload, reviewer, now)
        return {
            "record_id": record_id,
            "batch_id": row["batch_id"],
            "action": "skip",
            "ok": True,
            "idempotent": False,
            "review_status": "pending",
            "deferred": True,
            "decision_seq": row["decision_seq"],
            "reviewer": reviewer,
            "at": now,
            "skipped": True,
        }

    # --- release: 从暂存区退回待核对工作区（同样只追加事件）------------
    if action == "release":
        if status != "pending":
            raise FeedbackError(
                "INVALID_STATE_TRANSITION",
                f"记录 {record_id} 当前状态为 {status}，只有 pending 可以退回待核对",
                {"record_id": record_id, "status": status, "action": "release"},
            )
        payload = {
            "action": "release",
            "review_status": "pending",
            "released": True,
            "note": reason or "",
            "decision_seq": row["decision_seq"],
        }
        _event_row(con, record_id, "skipped", payload, reviewer, now)
        return {
            "record_id": record_id,
            "batch_id": row["batch_id"],
            "action": "release",
            "ok": True,
            "idempotent": False,
            "review_status": "pending",
            "deferred": False,
            "decision_seq": row["decision_seq"],
            "reviewer": reviewer,
            "at": now,
            "released": True,
        }

    # --- cancel: pending -> cancelled -------------------------------------
    if action == "cancel":
        if not isinstance(reason, str) or reason.strip() == "":
            raise FeedbackError("VALIDATION_ERROR", "cancel 需要非空 --reason", {"path": "reason"})
        if status != "pending":
            raise FeedbackError(
                "INVALID_STATE_TRANSITION",
                f"记录 {record_id} 当前状态为 {status}，只有 pending 可以 cancel",
                {"record_id": record_id, "status": status, "action": "cancel"},
            )
        con.execute(
            "UPDATE review_records SET review_status='cancelled', reviewer=?, reviewed_at=? WHERE record_id=?",
            (reviewer, now, record_id),
        )
        payload = {
            "action": "cancel",
            "reason": reason,
            "previous_status": status,
            "review_status": "cancelled",
            "decision_seq": 0,
        }
        _event_row(con, record_id, "cancelled", payload, reviewer, now)
        return {
            "record_id": record_id,
            "batch_id": row["batch_id"],
            "action": "cancel",
            "ok": True,
            "idempotent": False,
            "review_status": "cancelled",
            "decision_seq": 0,
            "reviewer": reviewer,
            "reason": reason,
            "at": now,
        }

    target_status, target_human, target_ctype, db_action = _intended_outcome(row, action, value, source)

    if status == "cancelled":
        raise FeedbackError(
            "INVALID_STATE_TRANSITION",
            f"记录 {record_id} 已取消，不能再执行 {action}",
            {"record_id": record_id, "status": status, "action": action},
        )

    if status in DECIDED_STATUSES:
        same = status == target_status and (
            target_status != "corrected" or row["human_corrected_value"] == target_human
        )
        # Re-submitting the value already in force is the same effective decision, whatever
        # the earlier correction_type. `confirm` stays an explicit supersede step (history).
        if not same and action == "submit" and target_status == "confirmed" \
                and status in ("confirmed", "corrected") and row["final_value"] == target_human:
            same = True
        if same:
            return {
                "record_id": record_id,
                "batch_id": row["batch_id"],
                "action": action,
                "ok": True,
                "idempotent": True,
                "review_status": status,
                "final_value": row["final_value"],
                "human_corrected_value": row["human_corrected_value"],
                "correction_type": row["correction_type"],
                "decision_seq": row["decision_seq"],
                "reviewer": row["reviewer"],
                "superseded": False,
            }
        if not supersede:
            raise FeedbackError(
                "RECORD_ALREADY_DECIDED",
                f"记录 {record_id} 已决策（{status}，值={row['human_corrected_value']!r}），"
                f"改为 {target_status}/{target_human!r} 需加 --supersede",
                {
                    "record_id": record_id,
                    "status": status,
                    "existing_value": row["human_corrected_value"],
                    "final_value": row["final_value"],
                    "requested_status": target_status,
                    "requested_value": target_human,
                },
            )

    # pending or supersede path: append a new decision version.
    prev_seq = row["decision_seq"]
    new_seq = prev_seq + 1
    prev_final = row["final_value"]
    prev_status = status
    is_supersede = 1 if status in DECIDED_STATUSES else 0

    if is_supersede:
        con.execute(
            "UPDATE correction_records SET approval_status='superseded' WHERE record_id=? AND approval_status='approved'",
            (record_id,),
        )
        _event_row(
            con,
            record_id,
            "superseded",
            {
                "superseded_decision_seq": prev_seq,
                "previous_status": prev_status,
                "previous_final_value": prev_final,
                "previous_human_corrected_value": row["human_corrected_value"],
                "previous_correction_type": row["correction_type"],
                "new_status": target_status,
                "new_value": target_human,
                "reason": reason or "",
            },
            reviewer,
            now,
        )

    new_final = target_human if target_status in ("confirmed", "corrected", "keep_original") else prev_final
    if target_status == "rejected":
        new_human = None
        new_final = prev_final
        corrected_value = None
    elif target_status == "keep_original":
        new_human = row["original_value"]
        new_final = row["original_value"]
        corrected_value = row["original_value"]
    elif target_status == "corrected":
        new_human = target_human
        new_final = target_human
        corrected_value = target_human
    else:  # confirmed
        new_human = new_final
        corrected_value = new_final

    con.execute(
        """UPDATE review_records
           SET final_value=?, human_corrected_value=?, review_status=?, correction_type=?,
               reviewer=?, reviewed_at=?, decision_seq=?
           WHERE record_id=?""",
        (new_final, new_human, target_status, target_ctype, reviewer, now, new_seq, record_id),
    )

    correction_id = f"cr_{record_id}_{new_seq}"
    candidate_source = candidate_ref if (source == "candidate" and db_action == "adopt_candidate") else None
    con.execute(
        """INSERT INTO correction_records(
               correction_id, record_id, decision_seq, raw_ocr, previous_value, corrected_value,
               correction_reason, field_name, image_path, crop_path, reviewer, timestamp,
               approval_status, action, candidate_source, is_supersede)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            correction_id,
            record_id,
            new_seq,
            row["raw_ocr"],
            prev_final,
            corrected_value,
            reason,
            row["field_name"],
            row["image_path"],
            row["crop_path"],
            reviewer,
            now,
            "approved",
            db_action,
            candidate_source,
            is_supersede,
        ),
    )

    event_type = {
        "confirmed": "confirmed",
        "corrected": "corrected",
        "keep_original": "keep_original",
        "rejected": "rejected",
    }[target_status]
    payload = {
        "decision_seq": new_seq,
        "action": db_action,
        "correction_id": correction_id,
        "previous_status": prev_status,
        "previous_value": prev_final,
        "corrected_value": corrected_value,
        "final_value": new_final,
        "human_corrected_value": new_human,
        "correction_type": target_ctype,
        "reviewer": reviewer,
        "source": source,
        "candidate_source": candidate_source,
        "reason": reason or "",
        "is_supersede": bool(is_supersede),
    }
    _event_row(con, record_id, event_type, payload, reviewer, now)

    return {
        "record_id": record_id,
        "batch_id": row["batch_id"],
        "action": db_action,
        "ok": True,
        "idempotent": False,
        "previous_status": prev_status,
        "previous_final_value": prev_final,
        "review_status": target_status,
        "final_value": new_final,
        "human_corrected_value": new_human,
        "correction_type": target_ctype,
        "correction_id": correction_id,
        "decision_seq": new_seq,
        "is_supersede": bool(is_supersede),
        "superseded": bool(is_supersede),
        "reviewer": reviewer,
        "reviewed_at": now,
    }


def decide(
    con: sqlite3.Connection,
    project_root: Path,
    record_id: str,
    action: str,
    value: str | None = None,
    reason: str | None = None,
    source: str = "manual",
    candidate_ref: str | None = None,
    reviewer: str | None = None,
    supersede: bool = False,
) -> dict:
    """Public single-decision entry point. Returns result dict with warnings."""
    normalized_action = _normalize_action(action)
    reviewer_name = resolve_reviewer(reviewer)
    if source is None:
        source = "manual"
    if source not in ("manual", "candidate"):
        raise FeedbackError("VALIDATION_ERROR", "--source 必须是 manual 或 candidate", {"path": "source", "got": source})
    if source == "candidate" and candidate_ref is None:
        # candidate_ref is optional per the contract; record it as None.
        candidate_ref = None
    if source == "manual" and candidate_ref is not None:
        raise FeedbackError(
            "VALIDATION_ERROR", "--candidate-ref 仅在 --source candidate 时有效", {"path": "candidate-ref"}
        )
    if normalized_action == "cancel" and (not isinstance(reason, str) or reason.strip() == ""):
        raise FeedbackError("VALIDATION_ERROR", "cancel 需要非空 --reason", {"path": "reason"})
    if normalized_action == "submit" and value is None:
        raise FeedbackError("VALIDATION_ERROR", "submit 需要 --value", {"path": "value"})

    try:
        with transaction(con):
            result = _apply_decision(
                con,
                record_id,
                normalized_action,
                value,
                reason,
                source,
                candidate_ref,
                reviewer_name,
                supersede,
            )
    except FeedbackError:
        raise
    except sqlite3.Error as exc:
        raise FeedbackError("DB_ERROR", f"决策写入失败：{exc}", {"sqlite_error": str(exc)}) from exc

    row = _fetch_record_row(con, record_id)
    # The decision is already committed; a warning-check failure must never turn
    # a successful write into an error envelope.
    try:
        warnings = image_warnings(project_root, [row])
    except Exception:  # noqa: BLE001
        warnings = []
    result["warnings"] = warnings
    result["record"] = record_to_dict(row, project_root)
    return result


def submit_batch(
    con: sqlite3.Connection,
    project_root: Path,
    decisions,
    atomic: bool = False,
    reviewer: str | None = None,
) -> dict:
    """Apply a batch of decisions from a decisions.json payload."""
    if isinstance(decisions, dict):
        decisions = decisions.get("decisions")
    if not isinstance(decisions, list) or len(decisions) == 0:
        raise FeedbackError("VALIDATION_ERROR", "decisions 必须是非空数组（或 {\"decisions\": [...]}）", {"path": "decisions"})

    parsed: list[dict] = []
    for i, item in enumerate(decisions):
        p = f"decisions[{i}]"
        if not isinstance(item, dict):
            raise FeedbackError("VALIDATION_ERROR", f"{p} 必须是对象", {"path": p})
        rid = item.get("record_id")
        if not isinstance(rid, str) or rid.strip() == "":
            raise FeedbackError("VALIDATION_ERROR", f"{p}.record_id 必须是非空字符串", {"path": p + ".record_id"})
        action = _normalize_action(item.get("action", "submit"))
        source = item.get("source", "manual")
        if source is None:
            source = "manual"
        if source not in ("manual", "candidate"):
            raise FeedbackError("VALIDATION_ERROR", f"{p}.source 必须是 manual 或 candidate", {"path": p + ".source"})
        value = item.get("value")
        if value is not None and not isinstance(value, str):
            raise FeedbackError("VALIDATION_ERROR", f"{p}.value 必须是字符串或 null", {"path": p + ".value"})
        reason = item.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise FeedbackError("VALIDATION_ERROR", f"{p}.reason 必须是字符串或 null", {"path": p + ".reason"})
        cand = item.get("candidate_ref")
        if cand is not None and not isinstance(cand, str):
            raise FeedbackError("VALIDATION_ERROR", f"{p}.candidate_ref 必须是字符串或 null", {"path": p + ".candidate_ref"})
        sup = bool(item.get("supersede", False))
        item_reviewer = item.get("reviewer")
        reviewer_name = resolve_reviewer(item_reviewer if item_reviewer is not None else reviewer)
        if action == "submit":
            if value is None:
                raise FeedbackError("VALIDATION_ERROR", f"{p}: action=submit 需要 value", {"path": p + ".value"})
            value = value.strip()
            if value == "":
                raise FeedbackError("VALIDATION_ERROR", f"{p}.value 不能为空或纯空白", {"path": p + ".value"})
        if action == "cancel" and (not isinstance(reason, str) or reason.strip() == ""):
            raise FeedbackError("VALIDATION_ERROR", f"{p}: action=cancel 需要 reason", {"path": p + ".reason"})
        parsed.append(
            {
                "record_id": rid,
                "action": action,
                "value": value,
                "reason": reason,
                "source": source,
                "candidate_ref": cand,
                "reviewer": reviewer_name,
                "supersede": sup,
            }
        )

    results: list[dict] = []
    warnings: list[dict] = []

    if atomic:
        try:
            with transaction(con):
                for idx, item in enumerate(parsed):
                    try:
                        res = _apply_decision(
                            con,
                            item["record_id"],
                            item["action"],
                            item["value"],
                            item["reason"],
                            item["source"],
                            item["candidate_ref"],
                            item["reviewer"],
                            item["supersede"],
                        )
                    except FeedbackError as err:
                        # earlier successes in this atomic batch are rolled back
                        for prev in results:
                            prev["rolled_back"] = True
                        failed = {
                            "index": idx,
                            "record_id": item["record_id"],
                            "action": item["action"],
                            "ok": False,
                            "error": {"code": err.code, "message": err.message, "details": err.details},
                        }
                        results.append(failed)
                        for rest_idx in range(idx + 1, len(parsed)):
                            rest = parsed[rest_idx]
                            results.append(
                                {
                                    "index": rest_idx,
                                    "record_id": rest["record_id"],
                                    "action": rest["action"],
                                    "ok": False,
                                    "error": {"code": "NOT_APPLIED", "message": "原子批次已回滚，该项未执行"},
                                }
                            )
                        raise _AtomicBatchFailed(err, results) from err
                    res["index"] = idx
                    results.append(res)
        except _AtomicBatchFailed as aggr:
            warnings = _warnings_for_results(con, project_root, [r for r in results if r.get("ok")])
            raise FeedbackError(
                aggr.err.code,
                aggr.err.message,
                {
                    "atomic": True,
                    "rolled_back": True,
                    "total": len(parsed),
                    "applied": 0,
                    "failed": len(parsed),
                    "results": results,
                    "upstream_error": aggr.err.details,
                    "warnings": warnings,
                },
            ) from aggr
        except sqlite3.Error as exc:
            raise FeedbackError("DB_ERROR", f"批量决策写入失败：{exc}", {"sqlite_error": str(exc)}) from exc
    else:
        for idx, item in enumerate(parsed):
            try:
                with transaction(con):
                    res = _apply_decision(
                        con,
                        item["record_id"],
                        item["action"],
                        item["value"],
                        item["reason"],
                        item["source"],
                        item["candidate_ref"],
                        item["reviewer"],
                        item["supersede"],
                    )
            except FeedbackError as err:
                results.append(
                    {
                        "index": idx,
                        "record_id": item["record_id"],
                        "action": item["action"],
                        "ok": False,
                        "error": {"code": err.code, "message": err.message, "details": err.details},
                    }
                )
                continue
            except sqlite3.Error as exc:
                results.append(
                    {
                        "index": idx,
                        "record_id": item["record_id"],
                        "action": item["action"],
                        "ok": False,
                        "error": {"code": "DB_ERROR", "message": str(exc), "details": {}},
                    }
                )
                continue
            res["index"] = idx
            results.append(res)

    warnings = _warnings_for_results(con, project_root, [r for r in results if r.get("ok") and not r.get("rolled_back")])
    for r in results:
        r["status"] = r.get("review_status") if r.get("ok") else None

    ok_count = sum(1 for r in results if r.get("ok") and not r.get("rolled_back"))
    fail_count = len(results) - sum(1 for r in results if r.get("ok"))
    failed = [r for r in results if not r.get("ok")]
    if failed and atomic:
        first = failed[0]["error"]
        code = first.get("code", "VALIDATION_ERROR")
        if code == "NOT_APPLIED":
            code = "VALIDATION_ERROR"
        if code not in CODE_EXIT:
            code = "VALIDATION_ERROR"
        raise FeedbackError(
            code,
            f"submit-batch 部分失败：成功 {ok_count}，失败 {fail_count}（首个错误：{first.get('message')}）",
            {
                "atomic": bool(atomic),
                "rolled_back": False,
                "total": len(parsed),
                "applied": ok_count,
                "failed": fail_count,
                "results": results,
                "warnings": warnings,
            },
        )
    return {
        "total": len(parsed),
        "applied": ok_count,
        "failed": fail_count,
        "atomic": bool(atomic),
        "results": results,
        "warnings": warnings,
    }


class _AtomicBatchFailed(Exception):
    def __init__(self, err: FeedbackError, results: list):
        super().__init__(err.message)
        self.err = err
        self.results = results


def _warnings_for_results(con: sqlite3.Connection, project_root: Path, results: list[dict]) -> list[dict]:
    records_ids = []
    for r in results:
        rid = r.get("record_id")
        if rid and rid not in records_ids:
            records_ids.append(rid)
    rows = []
    for rid in records_ids:
        try:
            rows.append(_fetch_record_row(con, rid))
        except FeedbackError:
            continue
    try:
        return image_warnings(project_root, rows)
    except Exception:  # noqa: BLE001 - warnings are best-effort, never block writes
        return []
