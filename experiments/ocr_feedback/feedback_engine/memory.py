"""人工标注记忆库：让已确认的标注立即影响下一次识别（零训练、零算力）。

三条快速通道：
1. exact_memory_map: (字段, 归一化OCR串) -> 人工纠错真值，用于新批次即时套用；
2. few_shot_examples: 同字段已确认裁图 + raw→truth，注入 VLM 提示词做少样本；
3. export_paddle_rec: 导出裁图 + 真值到 PaddleOCR rec 训练格式，供后续本机微调。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

DECIDED = ("confirmed", "corrected", "keep_original")


def _norm(s: str) -> str:
    return str(s or "").strip().lower()


def _corpus_crop(project_root: Path, batch_id: str, record_id: str) -> Path | None:
    p = Path(project_root) / "runs" / "corpus" / str(batch_id) / f"{record_id}.jpg"
    return p if p.is_file() else None


def _decided_rows(con: sqlite3.Connection) -> list[sqlite3.Row]:
    """可作为「人工标注」的已决策记录。

    排除两类：
    1. memory_blocklist 中的记录（曾发生格坐标错位，标注不可信）；
    2. golden 整表自动标注的记录（candidate_source 以 'golden:' 开头）——
       2026-12-24 核验发现 golden 与照片存在系统性行列错位（1129 白班表 105 格中
       77 格与人工核对结果不一致），其真值是机器错位抄来的，绝不能进纠错记忆、
       少样本或训练导出。
    """
    marks = ",".join("?" for _ in DECIDED)
    return con.execute(
        f"""SELECT r.record_id, r.batch_id, r.image_path, r.grid_row, r.grid_col, r.field_name, r.field_type,
                   r.raw_ocr, r.final_value, r.human_corrected_value, r.review_status, r.reviewed_at,
                   r.decision_seq, r.suggested_candidates
            FROM review_records r
            LEFT JOIN memory_blocklist b ON b.record_id = r.record_id
            LEFT JOIN correction_records c
                   ON c.record_id = r.record_id AND c.decision_seq = r.decision_seq AND c.is_supersede = 0
            WHERE r.review_status IN ({marks}) AND b.record_id IS NULL
              AND COALESCE(c.candidate_source, '') NOT LIKE 'golden:%'
            ORDER BY r.reviewed_at DESC, r.decision_seq DESC, r.record_id DESC""",
        DECIDED,
    ).fetchall()


def exact_memory_map(con: sqlite3.Connection, *, corrections_only: bool = True) -> dict:
    """返回 {(field, norm(raw_ocr)): {...}}；多值冲突的键直接跳过，避免误套。

    corrections_only=True 时只收「人工改过」的样本（raw != truth），
    这类才是对 OCR 的净增益；OCR 本来就对的不需要记忆覆盖。
    """
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in _decided_rows(con):
        raw = str(r["raw_ocr"] or "").strip()
        truth = str(r["final_value"] if r["final_value"] is not None else "").strip()
        if not raw or not truth:
            continue
        if corrections_only and _norm(raw) == _norm(truth):
            continue
        # 加工要求含数字的 OCR 串（22 / 当122 / 21-2）是多种工艺的歧义字形，
        # 其人工真值不唯一，禁止沉淀为自动填充记忆。
        if str(r["field_name"] or "") == "加工要求" and any(ch.isdigit() for ch in raw):
            continue
        key = (str(r["field_name"] or ""), _norm(raw))
        groups[key].append({
            "truth": truth,
            "record_id": r["record_id"],
            "batch_id": r["batch_id"],
            "status": r["review_status"],
            "reviewed_at": r["reviewed_at"],
        })
    out = {}
    for key, items in groups.items():
        truths = {x["truth"] for x in items}
        if len(truths) > 1:
            continue  # 同一 OCR 串人工给过不同答案 → 不自动套
        best = items[0]
        out[key] = {
            "field": key[0],
            "raw": key[1],
            "truth": best["truth"],
            "count": len(items),
            "record_id": best["record_id"],
            "batch_id": best["batch_id"],
            "reviewed_at": best["reviewed_at"],
        }
    return out


def clear_memory_candidates(con: sqlite3.Connection, batch_id: str | None = None) -> int:
    """清除 pending 记录里已过期的 `memory:` 候选（记忆被修正/隔离后残留的旧值）。"""
    if batch_id:
        rows = con.execute(
            "SELECT record_id, suggested_candidates FROM review_records "
            "WHERE batch_id=? AND review_status='pending' AND suggested_candidates LIKE '%memory:%'",
            (batch_id,),
        ).fetchall()
    else:
        rows = con.execute(
            "SELECT record_id, suggested_candidates FROM review_records "
            "WHERE review_status='pending' AND suggested_candidates LIKE '%memory:%'"
        ).fetchall()
    removed = 0
    for r in rows:
        try:
            cands = json.loads(r["suggested_candidates"] or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(cands, list):
            continue
        kept = [
            c for c in cands
            if not (isinstance(c, dict) and str(c.get("source", "")).startswith("memory:"))
        ]
        if len(kept) != len(cands):
            removed += len(cands) - len(kept)
            con.execute(
                "UPDATE review_records SET suggested_candidates=? WHERE record_id=?",
                (json.dumps(kept, ensure_ascii=False), r["record_id"]),
            )
    return removed


def clear_ambiguous_requirement_candidates(con: sqlite3.Connection, batch_id: str | None = None) -> int:
    """清除加工要求含数字 OCR 串（22/当122/21-2）上残留的 memory: 自动填充候选。"""
    sql = (
        "SELECT record_id, raw_ocr, suggested_candidates FROM review_records "
        "WHERE field_name='加工要求' AND review_status='pending' AND suggested_candidates LIKE '%memory:%'"
    )
    params: tuple = ()
    if batch_id:
        sql += " AND batch_id=?"
        params = (batch_id,)
    removed = 0
    for r in con.execute(sql, params).fetchall():
        if not any(ch.isdigit() for ch in str(r["raw_ocr"] or "")):
            continue
        try:
            cands = json.loads(r["suggested_candidates"] or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(cands, list):
            continue
        kept = [c for c in cands if not (isinstance(c, dict) and str(c.get("source", "")).startswith("memory:"))]
        if len(kept) != len(cands):
            removed += len(cands) - len(kept)
            con.execute(
                "UPDATE review_records SET suggested_candidates=? WHERE record_id=?",
                (json.dumps(kept, ensure_ascii=False), r["record_id"]),
            )
    return removed


def apply_memory_to_batch(
    con: sqlite3.Connection,
    project_root: Path,
    batch_id: str,
    *,
    refresh: bool = True,
) -> dict:
    """把人工纠错记忆作为候选写入本批 pending 记录（不改 final_value，需人工 Enter 确认）。

    refresh=True（默认）会先清掉本批 pending 记录里已有的 `memory:` 候选再重套，
    保证记忆被修正/隔离后不会残留旧候选。
    """
    mem = exact_memory_map(con)
    cleared = clear_memory_candidates(con, batch_id) if refresh else 0
    cleared += clear_ambiguous_requirement_candidates(con, batch_id)
    rows = con.execute(
        """SELECT record_id, field_name, raw_ocr, suggested_candidates
           FROM review_records WHERE batch_id=? AND review_status='pending'""",
        (batch_id,),
    ).fetchall()
    matched = 0
    written = 0
    for r in rows:
        if str(r["field_name"] or "") == "加工要求" and any(ch.isdigit() for ch in str(r["raw_ocr"] or "")):
            continue
        key = (str(r["field_name"] or ""), _norm(r["raw_ocr"]))
        hit = mem.get(key)
        if not hit:
            continue
        matched += 1
        try:
            cands = json.loads(r["suggested_candidates"] or "[]")
            if not isinstance(cands, list):
                cands = []
        except (TypeError, ValueError):
            cands = []
        if any(str(c.get("source", "")).startswith("memory:") for c in cands if isinstance(c, dict)):
            continue
        cands.append({
            "source": "memory:人工纠错记忆",
            "value": hit["truth"],
            "score": 1.0,
            "note": f"历史人工纠错 {hit['count']} 次",
            "record_id": hit["record_id"],
        })
        con.execute(
            "UPDATE review_records SET suggested_candidates=? WHERE record_id=?",
            (json.dumps(cands, ensure_ascii=False), r["record_id"]),
        )
        written += 1
    return {
        "batch_id": batch_id,
        "memory_entries": len(mem),
        "matched": matched,
        "written": written,
        "cleared_stale": cleared,
    }


def rebuild_memory_candidates(con: sqlite3.Connection, project_root: Path) -> dict:
    """全库重建 pending 记录的纠错记忆候选：先清过期候选，再按当前记忆重套。"""
    cleared = clear_memory_candidates(con, None)
    cleared += clear_ambiguous_requirement_candidates(con, None)
    batches = [
        r[0]
        for r in con.execute(
            "SELECT DISTINCT batch_id FROM review_records WHERE review_status='pending' ORDER BY batch_id"
        ).fetchall()
    ]
    matched = written = 0
    for batch_id in batches:
        res = apply_memory_to_batch(con, project_root, batch_id, refresh=False)
        matched += res["matched"]
        written += res["written"]
    return {
        "batches": len(batches),
        "cleared_stale": cleared,
        "matched": matched,
        "written": written,
    }


def few_shot_examples(
    con: sqlite3.Connection,
    project_root: Path,
    field_name: str,
    field_type: str,
    *,
    limit: int = 3,
    exclude_batch: str | None = None,
) -> list[dict]:
    """挑同字段、带裁图、已人工确认的近样本，供 VLM few-shot 提示词使用。"""
    out = []
    seen_truth = set()
    for r in _decided_rows(con):
        if str(r["field_name"] or "") != str(field_name or ""):
            continue
        if exclude_batch and r["batch_id"] == exclude_batch:
            continue
        truth = str(r["final_value"] if r["final_value"] is not None else "").strip()
        raw = str(r["raw_ocr"] or "").strip()
        if not truth or truth.lower() in ("na", "null", "none", "-", "空"):
            continue
        if truth == str(field_name or "") or len(truth) > 40:
            continue
        if truth in seen_truth:
            continue
        crop = _corpus_crop(project_root, r["batch_id"], r["record_id"])
        if crop is None:
            continue
        if field_type == "number" and _norm(raw) == _norm(truth):
            # 数字格优先给「人工纠错过」的样本，少用本来就对的
            continue
        seen_truth.add(truth)
        out.append({
            "jpeg_bytes": crop.read_bytes(),
            "record_id": r["record_id"],
            "raw_ocr": raw,
            "truth": truth,
            "status": r["review_status"],
        })
        if len(out) >= limit:
            break
    return out


def export_paddle_rec(con: sqlite3.Connection, project_root: Path, out_dir: Path) -> dict:
    """导出 PaddleOCR 文字识别微调数据集（仅导出，不训练）。"""
    out_dir = Path(out_dir)
    img_dir = out_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    lines = []
    meta = []
    skipped = 0
    for r in _decided_rows(con):
        truth = str(r["final_value"] if r["final_value"] is not None else "").strip()
        if not truth or truth.lower() in ("na", "null", "none", "-", "空"):
            continue
        crop = _corpus_crop(project_root, r["batch_id"], r["record_id"])
        if crop is None:
            skipped += 1
            continue
        name = f"{r['batch_id']}_{r['record_id']}.jpg"
        dst = img_dir / name
        if not dst.exists():
            shutil.copy2(crop, dst)
        lines.append(f"images/{name}\t{truth}")
        meta.append({
            "image": f"images/{name}",
            "label": truth,
            "field": r["field_name"],
            "field_type": r["field_type"],
            "raw_ocr": r["raw_ocr"],
            "status": r["review_status"],
        })
    (out_dir / "rec_gt_train.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"out_dir": str(out_dir), "samples": len(lines), "skipped_no_crop": skipped}


def purge_batch_memory(con: sqlite3.Connection, source_batch_id: str, reason: str = "") -> dict:
    """隔离某批次的人工纠错记忆（如该批次曾发生格坐标错位）。

    不删除追加审计表；把该批次 record_id 写入 memory_blocklist，并从所有记录的
    suggested_candidates 中移除引用这些 record_id 的 memory: 候选。
    """
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ids = [
        r["record_id"]
        for r in con.execute("SELECT record_id FROM review_records WHERE batch_id = ?", (source_batch_id,)).fetchall()
    ]
    if not ids:
        return {"batch_id": source_batch_id, "blocked": 0, "cleaned_candidates": 0}
    for rid in ids:
        con.execute(
            "INSERT OR IGNORE INTO memory_blocklist(record_id, reason, created_at) VALUES (?, ?, ?)",
            (rid, reason or f"batch {source_batch_id} 记忆隔离", now),
        )
    blocked_ids = set(ids)
    cleaned = 0
    for r in con.execute(
        "SELECT record_id, suggested_candidates FROM review_records WHERE suggested_candidates LIKE '%memory:%'"
    ).fetchall():
        try:
            cands = json.loads(r["suggested_candidates"] or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(cands, list):
            continue
        kept = [
            c for c in cands
            if not (isinstance(c, dict)
                    and str(c.get("source", "")).startswith("memory:")
                    and str(c.get("record_id", "")) in blocked_ids)
        ]
        if len(kept) != len(cands):
            con.execute(
                "UPDATE review_records SET suggested_candidates=? WHERE record_id=?",
                (json.dumps(kept, ensure_ascii=False), r["record_id"]),
            )
            cleaned += len(cands) - len(kept)
    return {"batch_id": source_batch_id, "blocked": len(ids), "cleaned_candidates": cleaned}


def stats(con: sqlite3.Connection, project_root: Path) -> dict:
    rows = _decided_rows(con)
    corrected = sum(1 for r in rows if r["review_status"] == "corrected")
    with_crop = sum(1 for r in rows if _corpus_crop(Path(project_root), r["batch_id"], r["record_id"]))
    mem = exact_memory_map(con)
    return {
        "decided": len(rows),
        "corrected": corrected,
        "memory_entries": len(mem),
        "with_crop": with_crop,
    }
