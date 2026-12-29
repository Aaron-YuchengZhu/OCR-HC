"""本体归一（按表头字段分组，纯人工勾选合并）。

- 复核值（人工确认字面值）用于 OCR 训练 label，永不改写；
- 标准值单独存 record_canonical，作为业务交付/统计与备用归一资产；
- 标准值候选优先取生产词典规范值，允许手填。
"""

from __future__ import annotations

import csv
import json
import sqlite3
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
PROD_CSV_REL = Path("production/加硬表识别/data/领域映射表.csv")


def _now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def ensure_tables(con: sqlite3.Connection) -> None:
    con.execute(
        """CREATE TABLE IF NOT EXISTS record_canonical (
            record_id TEXT PRIMARY KEY,
            canonical_value TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'manual',
            updated_at TEXT NOT NULL
        )"""
    )
    con.execute(
        """CREATE TABLE IF NOT EXISTS canonical_terms (
            term_id TEXT PRIMARY KEY,
            field_name TEXT NOT NULL,
            canonical_value TEXT NOT NULL,
            aliases_json TEXT NOT NULL DEFAULT '[]',
            source TEXT NOT NULL DEFAULT 'manual',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (field_name, canonical_value)
        )"""
    )


def production_standard_values(root: Path) -> list[str]:
    """从生产词典「规范值」列读取标准值集合（去重、保序）。"""
    p = root / PROD_CSV_REL
    if not p.exists():
        return []
    out: list[str] = []
    with open(p, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            v = str(row.get("规范值") or "").strip()
            if v and v not in out:
                out.append(v)
    return out


def init_exact_from_production_dict(con: sqlite3.Connection, root: Path) -> dict:
    """复核值与生产词典标准值精确相等的已核对记录，先初始化标准值。"""
    ensure_tables(con)
    standards = set(production_standard_values(root))
    if not standards:
        return {"initialized": 0, "standards": 0}
    rows = con.execute(
        "SELECT record_id, final_value FROM review_records "
        "WHERE review_status IN ('confirmed','corrected','keep_original')"
    ).fetchall()
    n = 0
    now = _now()
    for r in rows:
        v = str(r["final_value"] or "").strip()
        if v in standards:
            cur = con.execute("INSERT OR IGNORE INTO record_canonical VALUES(?,?,?,?)",
                              (r["record_id"], v, "production_exact", now))
            n += cur.rowcount
    return {"initialized": n, "standards": len(standards)}


def groups(con: sqlite3.Connection, root: Path | None = None, field_name: str | None = None) -> dict:
    """按字段分组列出已核对记录的全部复核字面值及出现次数、当前标准值。"""
    ensure_tables(con)
    sql = """SELECT r.field_name, r.final_value, COUNT(*) AS n
             FROM review_records r
             WHERE r.review_status IN ('confirmed','corrected','keep_original')"""
    params: tuple = ()
    if field_name:
        sql += " AND r.field_name=?"
        params = (field_name,)
    sql += " GROUP BY r.field_name, r.final_value ORDER BY r.field_name, n DESC, r.final_value"
    rows = con.execute(sql, params).fetchall()
    canon_map = {r[0]: r[1] for r in con.execute("SELECT record_id, canonical_value FROM record_canonical")}
    by_field: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        val = str(r["final_value"] or "").strip()
        if not val:
            continue
        cids = [x[0] for x in con.execute(
            "SELECT record_id FROM review_records WHERE field_name=? AND final_value=? "
            "AND review_status IN ('confirmed','corrected','keep_original')",
            (r["field_name"], r["final_value"]),
        )]
        canons = sorted({canon_map.get(cid, "") for cid in cids} - {""})
        by_field[r["field_name"]].append({
            "value": val, "count": int(r["n"]), "canonical": canons[0] if len(canons) == 1 else "",
            "mixed_canonical": len(canons) > 1, "record_ids": cids,
        })
    fields = sorted(by_field.keys())
    return {
        "fields": fields,
        "groups": dict(by_field),
        "standards": production_standard_values(root) if root else production_standard_values(_root_from_con(con)),
    }


def _root_from_con(con: sqlite3.Connection) -> Path:
    row = con.execute("SELECT source_dir FROM batches LIMIT 1").fetchone()
    if row and row[0]:
        p = Path(str(row[0]))
        if p.is_absolute():
            return p
        # source_dir is relative to project root; locate production CSV upward
        cur = p.resolve()
        for _ in range(6):
            if (cur / PROD_CSV_REL).exists():
                return cur
            if cur.parent == cur:
                break
            cur = cur.parent
    return Path.cwd()


def merge(con: sqlite3.Connection, field_name: str, values: list[str],
          canonical_value: str, *, source: str = "manual") -> dict:
    """纯人工合并：把一组复核字面值映射到同一标准值；不改 review_records.final_value。"""
    ensure_tables(con)
    vals = [str(v).strip() for v in values if str(v or "").strip()]
    canon = str(canonical_value or "").strip()
    if not vals or not canon:
        raise ValueError("values 与 canonical_value 均不能为空")
    now = _now()
    existing = con.execute(
        "SELECT aliases_json FROM canonical_terms WHERE field_name=? AND canonical_value=?",
        (field_name, canon),
    ).fetchone()
    aliases = []
    if existing:
        try:
            aliases = json.loads(existing[0] or "[]")
        except (TypeError, ValueError):
            aliases = []
    for v in vals:
        if v not in aliases:
            aliases.append(v)
    con.execute(
        """INSERT INTO canonical_terms(term_id, field_name, canonical_value, aliases_json, source, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?)
           ON CONFLICT(field_name, canonical_value) DO UPDATE SET aliases_json=excluded.aliases_json, updated_at=excluded.updated_at""",
        (uuid.uuid4().hex[:16], field_name, canon, json.dumps(aliases, ensure_ascii=False), source, now, now),
    )
    affected = 0
    for v in vals:
        cur = con.execute(
            """INSERT INTO record_canonical(record_id, canonical_value, source, updated_at)
               SELECT record_id, ?, ?, ? FROM review_records
               WHERE field_name=? AND final_value=?
                 AND review_status IN ('confirmed','corrected','keep_original')
               ON CONFLICT(record_id) DO UPDATE SET
                 canonical_value=excluded.canonical_value,
                 source=excluded.source,
                 updated_at=excluded.updated_at""",
            (canon, source, now, field_name, v),
        )
        affected += cur.rowcount
    return {"field_name": field_name, "canonical_value": canon, "aliases": aliases,
            "affected_records": affected}
