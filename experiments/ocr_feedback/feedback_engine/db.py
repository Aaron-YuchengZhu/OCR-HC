"""SQLite connection, schema bootstrap and transaction helpers (T1 §3.7, §8)."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .errors import FeedbackError

SCHEMA_VERSION = 1
SCHEMA_PATH = Path(__file__).with_name("schema.sql")
DB_FILENAME = "feedback.db"

# Engine-generated timestamps use a fixed China Standard Time offset (UTC+08:00).
TZ = timezone(timedelta(hours=8))


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def compact_timestamp() -> str:
    return datetime.now(TZ).strftime("%Y%m%d-%H%M%S")


def _configure(con: sqlite3.Connection) -> None:
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=5000")
    con.execute("PRAGMA synchronous=NORMAL")


def db_path_for(store_root: Path) -> Path:
    return Path(store_root) / DB_FILENAME


def open_db(store_root: Path) -> sqlite3.Connection:
    """Open (creating the store directory and file if needed) and configure the DB.

    Schema bootstrap is the caller's job via ``initialize`` so that read commands
    never run DDL on a foreign database by accident.
    """
    store_root = Path(store_root)
    db_path = db_path_for(store_root)
    try:
        store_root.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
        _configure(con)
        # 旧库补列（仅在表已存在时；open_db 允许在 initialize 之前的空库上调用）
        _migrate_columns(con)
    except (OSError, sqlite3.Error) as exc:
        raise FeedbackError("DB_ERROR", f"无法打开数据库：{db_path}（{exc}）", {"db": str(db_path)}) from exc
    return con


def _migrate_columns(con: sqlite3.Connection) -> None:
    """兼容旧库增量补列：bbox（真实格坐标）、deleted_at（批次软删除）。"""
    tables = {
        r["name"]
        for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "review_records" in tables:
        cols = {r["name"] for r in con.execute("PRAGMA table_info(review_records)").fetchall()}
        if "bbox" not in cols:
            con.execute("ALTER TABLE review_records ADD COLUMN bbox TEXT")
    if "batches" in tables:
        cols = {r["name"] for r in con.execute("PRAGMA table_info(batches)").fetchall()}
        if "deleted_at" not in cols:
            con.execute("ALTER TABLE batches ADD COLUMN deleted_at TEXT")
    con.execute(
        """CREATE TABLE IF NOT EXISTS memory_blocklist (
             record_id  TEXT PRIMARY KEY,
             reason     TEXT,
             created_at TEXT NOT NULL
           )"""
    )


def initialize(con: sqlite3.Connection) -> None:
    """Apply schema.sql (idempotent) and check schema_version."""
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    try:
        con.executescript(sql)
        _migrate_columns(con)
        row = con.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
        if row is None:
            con.execute(
                "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
        else:
            raw = str(row["value"])
            try:
                found = int(raw)
            except ValueError:
                raise FeedbackError(
                    "SCHEMA_VERSION_MISMATCH",
                    f"数据库 schema_version 非法：{raw!r}",
                    {"found": raw, "expected": SCHEMA_VERSION},
                ) from None
            if found != SCHEMA_VERSION:
                raise FeedbackError(
                    "SCHEMA_VERSION_MISMATCH",
                    f"数据库 schema_version={found} 与引擎版本 {SCHEMA_VERSION} 不兼容",
                    {"found": found, "expected": SCHEMA_VERSION},
                )
    except FeedbackError:
        raise
    except sqlite3.Error as exc:
        raise FeedbackError("DB_ERROR", f"初始化数据库失败：{exc}", {"db": getattr(con, "database", None)}) from exc


def schema_version_of(con: sqlite3.Connection) -> int | None:
    """Read schema_version without modifying the DB; None when the table is missing."""
    try:
        row = con.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        return int(str(row[0]))
    except ValueError:
        return -1


@contextmanager
def transaction(con: sqlite3.Connection, immediate: bool = True):
    """Explicit transaction; rolls back on any exception."""
    con.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield con
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    else:
        con.execute("COMMIT")


def db_error(exc: sqlite3.Error, context: str = "数据库操作失败") -> FeedbackError:
    text = str(exc)
    for tag in ("IMMUTABLE_FIELD", "APPEND_ONLY", "INVALID_STATUS_TRANSITION"):
        if tag in text:
            return FeedbackError(tag, f"{context}：{tag}", {"sqlite_error": text})
    return FeedbackError("DB_ERROR", f"{context}：{exc}", {"sqlite_error": str(exc)})
