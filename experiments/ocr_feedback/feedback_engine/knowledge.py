"""Knowledge candidate review and approval (T3)."""

from __future__ import annotations

import json
import sqlite3
from datetime import date

from .db import now_iso, transaction
from .errors import FeedbackError
from .ingest import canonical_json

STATUSES = ("pending", "approved", "rejected", "deprecated", "all")


def _load(text, default):
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _candidate(con, cid: str) -> tuple[str, sqlite3.Row]:
    if not isinstance(cid, str):
        raise FeedbackError("CANDIDATE_NOT_FOUND", "候选 id 非法", {"id": cid})
    if cid.startswith("dc_"):
        row = con.execute("SELECT * FROM dictionary_candidates WHERE candidate_id=?", (cid,)).fetchone()
        kind = "dictionary"
    elif cid.startswith("rc_"):
        row = con.execute("SELECT * FROM rule_candidates WHERE rule_id=?", (cid,)).fetchone()
        kind = "rule"
    else:
        raise FeedbackError("CANDIDATE_NOT_FOUND", f"候选不存在：{cid}", {"id": cid})
    if row is None:
        raise FeedbackError("CANDIDATE_NOT_FOUND", f"候选不存在：{cid}", {"id": cid})
    return kind, row


def _dictionary_item(row) -> dict:
    item = {k: row[k] for k in row.keys()}
    item["kind"] = "dictionary"
    item["context"] = _load(item.get("context"), {})
    item["evidence_records"] = _load(item.get("evidence_records"), [])
    item["counter_examples"] = _load(item.get("counter_examples"), [])
    item["approvable"] = row["status"] == "pending"
    item["blocked_reason"] = None if item["approvable"] else "NOT_PENDING"
    item["evidence_preview"] = item["evidence_records"][:20]
    return item


def _rule_item(row) -> dict:
    item = {k: row[k] for k in row.keys()}
    item["kind"] = "rule"
    for key in ("applicable_fields", "trigger_conditions", "evidence", "counter_examples", "test_cases"):
        item[key] = _load(item.get(key), [])
    item["evidence_preview"] = item["evidence"][:20]
    if row["status"] != "pending":
        item["approvable"] = False
        item["blocked_reason"] = "NOT_PENDING"
    elif not item["test_cases"]:
        item["approvable"] = False
        item["blocked_reason"] = "RULE_REQUIRES_TEST_CASES"
    elif row["rule_type"].startswith("quantity_") and not item["evidence"]:
        item["approvable"] = False
        item["blocked_reason"] = "RULE_REQUIRES_EVIDENCE"
    else:
        item["approvable"] = True
        item["blocked_reason"] = None
    return item


def list_candidates(con, type_filter: str | None = None, status: str = "pending",
                    limit: int = 50, offset: int = 0) -> dict:
    if status not in STATUSES:
        raise FeedbackError("VALIDATION_ERROR", f"--status 非法：{status}", {"path": "status"})
    if not isinstance(limit, int) or limit < 1 or limit > 1000:
        raise FeedbackError("VALIDATION_ERROR", "--limit 必须在 1..1000", {"path": "limit"})
    if not isinstance(offset, int) or offset < 0:
        raise FeedbackError("VALIDATION_ERROR", "--offset 必须 >= 0", {"path": "offset"})
    items = []
    if type_filter in (None, "order", "lens", "process"):
        sql = "SELECT * FROM dictionary_candidates"
        params: list = []
        clauses = []
        if type_filter:
            clauses.append("dictionary_type=?")
            params.append(type_filter)
        if status != "all":
            clauses.append("status=?")
            params.append(status)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        for row in con.execute(sql, params).fetchall():
            items.append(_dictionary_item(row))
    if type_filter in (None, "rule"):
        sql = "SELECT * FROM rule_candidates"
        params = []
        if status != "all":
            sql += " WHERE status=?"
            params.append(status)
        for row in con.execute(sql, params).fetchall():
            items.append(_rule_item(row))
    id_key = lambda i: i.get("candidate_id") or i.get("rule_id")
    items.sort(key=lambda i: (i["created_at"], id_key(i)))
    total = len(items)
    page = items[offset : offset + limit]
    return {
        "items": page,
        "total": total,
        "limit": limit,
        "offset": offset,
        "type": type_filter,
        "status": status,
    }


def _check_date(value: str | None, path: str) -> str | None:
    if value is None:
        return None
    text = value.strip()
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise FeedbackError("VALIDATION_ERROR", f"{path} 必须是 YYYY-MM-DD", {"path": path, "got": value}) from exc
    return text


def approve(con, cid: str, reviewer: str, note: str | None = None,
            valid_from: str | None = None, valid_to: str | None = None) -> dict:
    reviewer = (reviewer or "").strip()
    if not reviewer:
        raise FeedbackError("VALIDATION_ERROR", "--reviewer 必填", {"path": "reviewer"})
    kind, row = _candidate(con, cid)
    item_id = "kb_" + cid
    if row["status"] == "approved":
        item = con.execute("SELECT * FROM knowledge_items WHERE item_id=?", (item_id,)).fetchone()
        if item is None:
            raise FeedbackError("INVALID_STATE_TRANSITION", "候选已批准但知识项缺失", {"id": cid})
        payload = _load(item["payload"], {})
        stored = payload.get("context") or {}
        got_from = _check_date(valid_from, "valid_from")
        got_to = _check_date(valid_to, "valid_to")
        if (got_from and got_from != stored.get("valid_from")) or (got_to and got_to != stored.get("valid_to")):
            raise FeedbackError("VALIDATION_ERROR", "有效期与已冻结知识项不一致", {"reason": "VALIDITY_CONFLICT"})
        return {
            "id": cid, "kind": kind, "status": "approved", "version": item["version"],
            "item_id": item_id, "idempotent": True,
            "approval": {"approved_by": item["approved_by"], "approved_at": item["approved_at"]},
        }
    if row["status"] in ("rejected", "deprecated"):
        raise FeedbackError("INVALID_STATE_TRANSITION", f"{row['status']} 不能批准", {"id": cid})

    if kind == "rule":
        tests = _load(row["test_cases"], [])
        evidence = _load(row["evidence"], [])
        if not tests:
            raise FeedbackError("VALIDATION_ERROR", "规则候选没有 test_cases", {"reason": "RULE_REQUIRES_TEST_CASES"})
        if row["rule_type"].startswith("quantity_") and not evidence:
            raise FeedbackError("VALIDATION_ERROR", "数量规则候选没有证据", {"reason": "RULE_REQUIRES_EVIDENCE"})
        if valid_from is not None or valid_to is not None:
            raise FeedbackError("VALIDATION_ERROR", "规则候选不接受有效期", {"path": "valid_from"})
    else:
        if row["dictionary_type"] != "order" and (valid_from is not None or valid_to is not None):
            raise FeedbackError("VALIDATION_ERROR", "只有 order 词典候选接受有效期", {"path": "valid_from"})
        got_from = _check_date(valid_from, "valid_from")
        got_to = _check_date(valid_to, "valid_to")
        if got_from and got_to and got_from > got_to:
            raise FeedbackError("VALIDATION_ERROR", "valid_from 不能晚于 valid_to", {"path": "valid_from"})

    struck = now_iso()
    with transaction(con, immediate=True):
        current = con.execute(
            "SELECT status FROM dictionary_candidates WHERE candidate_id=?" if kind == "dictionary"
            else "SELECT status FROM rule_candidates WHERE rule_id=?",
            (cid,),
        ).fetchone()
        if current is None or current["status"] != "pending":
            raise FeedbackError("INVALID_STATE_TRANSITION", "候选状态已变化", {"id": cid})
        version = con.execute("SELECT COALESCE(MAX(version),0)+1 FROM knowledge_releases").fetchone()[0]
        con.execute(
            "INSERT INTO knowledge_releases(version, created_at, created_by, note) VALUES (?,?,?,?)",
            (version, struck, reviewer, note),
        )
        if kind == "dictionary":
            context = _load(row["context"], {})
            if row["dictionary_type"] == "order":
                context["valid_from"] = _check_date(valid_from, "valid_from")
                context["valid_to"] = _check_date(valid_to, "valid_to")
            payload = {
                "candidate_id": cid,
                "dictionary_type": row["dictionary_type"],
                "source_value": row["source_value"],
                "target_value": row["target_value"],
                "context": context,
                "evidence_records": _load(row["evidence_records"], []),
                "counter_examples": _load(row["counter_examples"], []),
                "note": row["note"],
            }
            item_type = "dictionary"
        else:
            payload = {
                "rule_id": cid,
                "rule_type": row["rule_type"],
                "description": row["description"],
                "applicable_fields": _load(row["applicable_fields"], []),
                "trigger_conditions": _load(row["trigger_conditions"], []),
                "candidate_generation_logic": row["candidate_generation_logic"],
                "evidence": _load(row["evidence"], []),
                "counter_examples": _load(row["counter_examples"], []),
                "test_cases": _load(row["test_cases"], []),
                "note": row["note"],
            }
            item_type = "rule"
        con.execute(
            """INSERT INTO knowledge_items
               (item_id, item_type, candidate_id, dictionary_type, rule_type, payload, version,
                approved_by, approved_at, active)
               VALUES (?,?,?,?,?,?,?,?,?,1)""",
            (
                item_id, item_type, cid,
                row["dictionary_type"] if kind == "dictionary" else None,
                row["rule_type"] if kind == "rule" else None,
                canonical_json(payload), version, reviewer, struck,
            ),
        )
        if kind == "dictionary":
            con.execute(
                """UPDATE dictionary_candidates
                   SET status='approved', reviewer=?, approved_at=?, version=?, note=COALESCE(?,note)
                   WHERE candidate_id=? AND status='pending'""",
                (reviewer, struck, version, note, cid),
            )
        else:
            con.execute(
                """UPDATE rule_candidates
                   SET status='approved', reviewer=?, approved_at=?, version=?, note=COALESCE(?,note)
                   WHERE rule_id=? AND status='pending'""",
                (reviewer, struck, version, note, cid),
            )
    return {
        "id": cid, "kind": kind, "status": "approved", "version": version,
        "item_id": item_id, "idempotent": False,
        "approval": {"approved_by": reviewer, "approved_at": struck},
    }


def reject(con, cid: str, reviewer: str, note: str | None = None) -> dict:
    reviewer = (reviewer or "").strip()
    if not reviewer:
        raise FeedbackError("VALIDATION_ERROR", "--reviewer 必填", {"path": "reviewer"})
    kind, row = _candidate(con, cid)
    if row["status"] == "rejected":
        return {"id": cid, "kind": kind, "status": "rejected", "item_id": None, "active": False, "idempotent": True}
    if row["status"] != "pending":
        raise FeedbackError("INVALID_STATE_TRANSITION", f"{row['status']} 不能 reject", {"id": cid})
    with transaction(con, immediate=True):
        table = "dictionary_candidates" if kind == "dictionary" else "rule_candidates"
        col = "candidate_id" if kind == "dictionary" else "rule_id"
        con.execute(
            f"UPDATE {table} SET status='rejected', reviewer=?, note=COALESCE(?,note) WHERE {col}=? AND status='pending'",
            (reviewer, note, cid),
        )
    return {"id": cid, "kind": kind, "status": "rejected", "item_id": None, "active": False, "idempotent": False}


def deprecate(con, cid: str, reviewer: str, note: str | None = None) -> dict:
    reviewer = (reviewer or "").strip()
    if not reviewer:
        raise FeedbackError("VALIDATION_ERROR", "--reviewer 必填", {"path": "reviewer"})
    kind, row = _candidate(con, cid)
    item_id = "kb_" + cid
    if row["status"] == "deprecated":
        return {"id": cid, "kind": kind, "status": "deprecated", "item_id": item_id, "active": False, "idempotent": True}
    if row["status"] != "approved":
        raise FeedbackError("INVALID_STATE_TRANSITION", f"{row['status']} 不能 deprecate", {"id": cid})
    struck = now_iso()
    append = f"deprecated by {reviewer}" + (f": {note}" if note else "")
    with transaction(con, immediate=True):
        con.execute(
            "UPDATE knowledge_items SET active=0, deprecated_at=? WHERE item_id=? AND active=1",
            (struck, item_id),
        )
        table = "dictionary_candidates" if kind == "dictionary" else "rule_candidates"
        col = "candidate_id" if kind == "dictionary" else "rule_id"
        con.execute(
            f"""UPDATE {table} SET status='deprecated', deprecated_at=?, reviewer=?,
                note=CASE WHEN note IS NULL OR note='' THEN ? ELSE note || char(10) || ? END
                WHERE {col}=?""",
            (struck, reviewer, append, append, cid),
        )
    return {"id": cid, "kind": kind, "status": "deprecated", "item_id": item_id, "active": False, "idempotent": False}
