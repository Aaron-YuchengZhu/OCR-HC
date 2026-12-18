"""Deterministic JSONL/CSV export and SQLite backup/restore (T1 §5.9, §8)."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .db import SCHEMA_VERSION, compact_timestamp, db_path_for, open_db, schema_version_of, initialize
from .errors import FeedbackError
from .review import _event_to_dict, _correction_to_dict, _require_batch

EXPORT_COLUMNS = [
    "record_id",
    "batch_id",
    "image_path",
    "grid_row",
    "grid_col",
    "field_name",
    "raw_ocr",
    "original_value",
    "rule_value",
    "final_value",
    "human_corrected_value",
    "confidence",
    "agree",
    "review_status",
    "correction_type",
    "reviewer",
    "created_at",
    "reviewed_at",
    "business_rule_flags",
    "suggested_candidates",
]

INCLUDE_CHOICES = ("corrections", "events")

KNOWLEDGE_COLUMNS = [
    "item_id",
    "item_type",
    "candidate_id",
    "dictionary_type",
    "rule_type",
    "version",
    "approved_by",
    "approved_at",
    "active",
    "deprecated_at",
    "payload_json",
]


def _parse_json(text, default):
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _export_rows(con: sqlite3.Connection, batch: str | None) -> list[sqlite3.Row]:
    where = ""
    params: list = []
    if batch is not None:
        _require_batch(con, batch)
        where = "WHERE r.batch_id = ?"
        params.append(batch)
    return con.execute(
        f"""SELECT r.*, b.evidence_sha256 AS evidence_sha256
            FROM review_records r JOIN batches b ON b.batch_id = r.batch_id
            {where}
            ORDER BY r.batch_id, r.image_path, r.grid_row, r.grid_col, r.field_name, r.record_id""",
        params,
    ).fetchall()


def _jsonl_item(row: sqlite3.Row) -> dict:
    return {
        "record_id": row["record_id"],
        "batch_id": row["batch_id"],
        "evidence_sha256": row["evidence_sha256"],
        "image_id": row["image_id"],
        "image_path": row["image_path"],
        "crop_path": row["crop_path"],
        "grid_row": row["grid_row"],
        "grid_col": row["grid_col"],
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


def build_export(
    con: sqlite3.Connection,
    fmt: str,
    batch: str | None = None,
    include: list[str] | None = None,
    bom: bool = False,
    include_knowledge: bool = False,
) -> tuple[str, int]:
    """Return (content, record_count). Content is deterministic for the same DB state."""
    if fmt not in ("jsonl", "csv"):
        raise FeedbackError("VALIDATION_ERROR", "--format 必须是 jsonl 或 csv", {"path": "format", "got": fmt})
    includes = set(include or [])
    unknown = includes - set(INCLUDE_CHOICES)
    if unknown:
        raise FeedbackError(
            "VALIDATION_ERROR", f"未知 --include 值：{sorted(unknown)}（允许 {list(INCLUDE_CHOICES)}）", {"path": "include"}
        )
    rows = _export_rows(con, batch)

    if fmt == "jsonl":
        lines = []
        for row in rows:
            item = _jsonl_item_with_includes(con, row, includes)
            lines.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
        if include_knowledge:
            for row in _knowledge_rows(con):
                item = _jsonl_knowledge_item(row)
                lines.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
        content = "".join(line + "\n" for line in lines)
        return content, len(rows)

    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(EXPORT_COLUMNS)
    for row in rows:
        writer.writerow(
            [
                row["record_id"],
                row["batch_id"],
                row["image_path"],
                row["grid_row"],
                row["grid_col"],
                row["field_name"],
                row["raw_ocr"],
                "" if row["original_value"] is None else row["original_value"],
                "" if row["rule_value"] is None else row["rule_value"],
                "" if row["final_value"] is None else row["final_value"],
                "" if row["human_corrected_value"] is None else row["human_corrected_value"],
                "" if row["confidence"] is None else row["confidence"],
                "" if row["agree"] is None else row["agree"],
                row["review_status"],
                row["correction_type"],
                "" if row["reviewer"] is None else row["reviewer"],
                row["created_at"],
                "" if row["reviewed_at"] is None else row["reviewed_at"],
                json.dumps(_parse_json(row["business_rule_flags"], []), ensure_ascii=False, separators=(",", ":")),
                json.dumps(_parse_json(row["suggested_candidates"], []), ensure_ascii=False, separators=(",", ":")),
            ]
        )
    content = buf.getvalue()
    if bom:
        content = "\ufeff" + content
    return content, len(rows)


def _knowledge_rows(con: sqlite3.Connection) -> list[sqlite3.Row]:
    return con.execute(
        "SELECT * FROM knowledge_items WHERE active=1 ORDER BY version ASC, item_id ASC"
    ).fetchall()


def _jsonl_knowledge_item(row: sqlite3.Row) -> dict:
    payload = _parse_json(row["payload"], {})
    out = {key: row[key] for key in KNOWLEDGE_COLUMNS[:-1]}
    out["active"] = bool(row["active"])
    out["type"] = "knowledge_item"
    out["payload"] = payload
    return out


def build_knowledge_csv(con: sqlite3.Connection, bom: bool = False) -> tuple[str, int]:
    rows = _knowledge_rows(con)
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(KNOWLEDGE_COLUMNS)
    for row in rows:
        writer.writerow(
            [
                row["item_id"],
                row["item_type"],
                row["candidate_id"],
                "" if row["dictionary_type"] is None else row["dictionary_type"],
                "" if row["rule_type"] is None else row["rule_type"],
                row["version"],
                row["approved_by"],
                row["approved_at"],
                row["active"],
                "" if row["deprecated_at"] is None else row["deprecated_at"],
                json.dumps(_parse_json(row["payload"], {}), ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            ]
        )
    content = buf.getvalue()
    if bom:
        content = "\ufeff" + content
    return content, len(rows)


def _jsonl_item_with_includes(con: sqlite3.Connection, row: sqlite3.Row, includes: set[str]) -> dict:
    item = _jsonl_item(row)
    if "corrections" in includes:
        item["corrections"] = [
            _correction_to_dict(c)
            for c in con.execute(
                "SELECT * FROM correction_records WHERE record_id = ? ORDER BY decision_seq", (row["record_id"],)
            ).fetchall()
        ]
    if "events" in includes:
        item["events"] = [
            _event_to_dict(e)
            for e in con.execute(
                "SELECT * FROM review_events WHERE record_id = ? ORDER BY event_id", (row["record_id"],)
            ).fetchall()
        ]
    return item


# ---------------------------------------------------------------------------
# backup / restore
# ---------------------------------------------------------------------------
def backup_db(con: sqlite3.Connection, target: Path) -> dict:
    target = Path(target)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        dest = sqlite3.connect(str(target))
        try:
            con.backup(dest)
            dest.execute("PRAGMA journal_mode=DELETE")
        finally:
            dest.close()
    except (OSError, sqlite3.Error) as exc:
        raise FeedbackError("IO_ERROR", f"备份失败：{exc}", {"to": str(target)}) from exc
    check = sqlite3.connect(str(target))
    try:
        row = check.execute("PRAGMA integrity_check").fetchone()
    finally:
        check.close()
    return {
        "to": str(target),
        "bytes": target.stat().st_size,
        "integrity_check": row[0] if row else "unknown",
    }


def restore_db(store_root: Path, source: Path) -> dict:
    """Validate and restore a backup, preserving the current DB as <db>.bak-<timestamp>."""
    source = Path(source)
    if not source.is_file():
        raise FeedbackError("IO_ERROR", f"备份文件不存在：{source}", {"from": str(source)})
    db_path = db_path_for(store_root)
    if source.resolve() == db_path.resolve():
        raise FeedbackError("VALIDATION_ERROR", "restore 的 --from 不能与当前数据库相同", {"from": str(source)})

    # validate the source before touching the live DB
    try:
        src = sqlite3.connect(str(source))
    except sqlite3.Error as exc:
        raise FeedbackError("DB_ERROR", f"无法打开备份文件：{exc}", {"from": str(source)}) from exc
    try:
        try:
            ic = src.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.DatabaseError as exc:
            raise FeedbackError("DB_ERROR", f"备份文件不是有效的 SQLite 数据库：{exc}", {"from": str(source)}) from exc
        if ic is None or ic[0] != "ok":
            raise FeedbackError(
                "DB_ERROR", f"备份文件 integrity_check 失败：{ic[0] if ic else 'unknown'}", {"from": str(source)}
            )
        version = schema_version_of(src)
        if version != SCHEMA_VERSION:
            raise FeedbackError(
                "SCHEMA_VERSION_MISMATCH",
                f"备份 schema_version={version} 与当前引擎 {SCHEMA_VERSION} 不一致，拒绝恢复",
                {"from": str(source), "found": version, "expected": SCHEMA_VERSION},
            )
        fk = src.execute("PRAGMA foreign_key_check").fetchall()
        if fk:
            raise FeedbackError("DB_ERROR", f"备份文件 foreign_key_check 失败：{len(fk)} 行", {"from": str(source)})
        records = src.execute("SELECT COUNT(*) FROM review_records").fetchone()[0]
        batches = src.execute("SELECT COUNT(*) FROM batches").fetchone()[0]

        # preserve the current DB if it exists
        preserved = None
        if db_path.is_file():
            stamp = compact_timestamp()
            bak = db_path.with_name(f"{db_path.name}.bak-{stamp}")
            n = 2
            while bak.exists():
                bak = db_path.with_name(f"{db_path.name}.bak-{stamp}-{n}")
                n += 1
            live = open_db(store_root)
            try:
                dest = sqlite3.connect(str(bak))
                try:
                    live.backup(dest)
                finally:
                    dest.close()
            finally:
                live.close()
            preserved = str(bak)

        # swap in the backup: remove the live DB and its WAL/SHM sidecars first
        for sidecar in (db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")):
            try:
                sidecar.unlink()
            except FileNotFoundError:
                pass
        dest = sqlite3.connect(str(db_path))
        try:
            src.backup(dest)
            dest.execute("PRAGMA journal_mode=WAL")
        finally:
            dest.close()
    except FeedbackError:
        raise
    except sqlite3.Error as exc:
        raise FeedbackError("DB_ERROR", f"恢复失败：{exc}", {"from": str(source)}) from exc
    finally:
        src.close()

    con = open_db(store_root)
    try:
        initialize(con)
        ic = con.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        con.close()
    return {
        "restored_from": str(source),
        "db_path": str(db_path),
        "previous_backup": preserved,
        "schema_version": SCHEMA_VERSION,
        "integrity_check": ic,
        "records": records,
        "batches": batches,
    }
