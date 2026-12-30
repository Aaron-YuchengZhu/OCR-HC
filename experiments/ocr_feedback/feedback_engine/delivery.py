"""实时自动交付：每次人工确认后同步 CSV、按人工复核值归档裁图、输出训练字形字典与 rec_gt.txt。

设计约束：
- 源图文件名永不改动（保 images.sha256 / bbox / 错位批次指纹的审计链）；
- 只有人工确认后的裁图副本才按「人工复核值」命名归档到 runs/labeled/<复核值>/<record_id>.jpg；
- 训练 label 用人工确认字面值（不是本体标准值）；标准值单独存列；
- 所有写入 best-effort，绝不因交付同步失败而回滚人工决策。
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import sqlite3
import tempfile
from collections import defaultdict
from pathlib import Path

DELIVERY_REL = Path("runs/delivery")
LABELED_REL = Path("runs/labeled")
TRAINING_REL = Path("runs/training")
CORPUS_MANIFEST_REL = Path("runs/corpus/manifest.csv")

DELIVERY_HEADER = ["行·列", "字段", "OCR原文", "复核值", "标准值", "状态", "图片路径"]
GLYPH_HEADER = ["标准真值", "可能字形", "来源", "次数", "裁图清单"]
MANIFEST_HEADER = ["record_id", "batch", "field", "truth", "raw_ocr", "canonical_value",
                   "recorder", "date", "crop_path", "decision_source"]


def safe_dirname(value: str) -> str:
    """把人工复核值转成安全目录名（保留中文/字母/连字符，替换路径分隔符等）。"""
    s = str(value or "").strip()
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s)
    s = s.strip(". ")
    return s[:120] or "未命名"


def label_dir_map(con: sqlite3.Connection, extra_truths: list[str] | None = None) -> dict[str, str]:
    """复核值 → 归档目录名。

    Windows 文件系统大小写不敏感：仅大小写不同（或清洗后同名）的复核值不能共用同一目录，
    否则标签会混（如 TOO / Too、KC / kc）。撞名的值统一加 __<短哈希> 后缀区分，其余原样。
    """
    try:
        truths = [str(r[0]).strip() for r in con.execute(
            "SELECT DISTINCT final_value FROM review_records "
            "WHERE review_status IN ('confirmed','corrected','keep_original') AND final_value IS NOT NULL"
        )]
    except sqlite3.Error:
        truths = []
    truths.extend(str(t).strip() for t in (extra_truths or []) if str(t or "").strip())
    groups: dict[str, set[str]] = defaultdict(set)
    for t in truths:
        if t:
            groups[safe_dirname(t).lower()].add(t)
    out: dict[str, str] = {}
    for vals in groups.values():
        for t in vals:
            base = safe_dirname(t)
            out[t] = base if len(vals) == 1 else f"{base}__{hashlib.sha1(t.encode('utf-8')).hexdigest()[:4]}"
    return out


def labeled_rel_for(root: Path, record_id: str, truth, label_dirs: dict[str, str] | None = None) -> str:
    """该记录当前真值对应的重命名归档路径（runs/labeled/<复核值>/<record_id>.jpg 存在才返回）。"""
    t = str(truth if truth is not None else "").strip()
    if not t or t.lower() in ("na", "null", "none", "-", "空"):
        return ""
    d = (label_dirs or {}).get(t) or safe_dirname(t)
    p = root / LABELED_REL / d / f"{record_id}.jpg"
    try:
        return p.relative_to(root).as_posix() if p.is_file() else ""
    except (OSError, ValueError):
        return ""


def canonical_of(con: sqlite3.Connection, record_id: str) -> str:
    try:
        con.execute("SELECT 1 FROM record_canonical LIMIT 1")
    except sqlite3.Error:
        return ""
    row = con.execute(
        "SELECT canonical_value FROM record_canonical WHERE record_id=?", (record_id,)
    ).fetchone()
    return str(row[0] or "") if row else ""


def _atomic_write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".delivery_", suffix=".csv", dir=str(path.parent))
    try:
        with open(fd, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(rows)
        Path(tmp).replace(path)
    finally:
        try:
            if Path(tmp).exists():
                Path(tmp).unlink()
        except OSError:
            pass


def _decided_records(con: sqlite3.Connection, batch_id: str | None = None,
                     include_deleted: bool = False) -> list[sqlite3.Row]:
    params: tuple = ()
    if batch_id:
        sql = """SELECT * FROM review_records
                 WHERE review_status IN ('confirmed','corrected','keep_original') AND batch_id=?"""
        params = (batch_id,)
    elif include_deleted:
        sql = """SELECT * FROM review_records
                 WHERE review_status IN ('confirmed','corrected','keep_original')"""
    else:
        # 训练数据不带已软删除的批次（重复上传的旧表，2026-12-28 用户确认）
        has_batches = False
        try:
            has_batches = "deleted_at" in {r[1] for r in con.execute("PRAGMA table_info(batches)")}
        except sqlite3.Error:
            has_batches = False
        if has_batches:
            sql = """SELECT r.* FROM review_records r JOIN batches b ON b.batch_id = r.batch_id
                     WHERE r.review_status IN ('confirmed','corrected','keep_original')
                       AND b.deleted_at IS NULL"""
        else:
            sql = """SELECT * FROM review_records
                     WHERE review_status IN ('confirmed','corrected','keep_original')"""
    sql += " ORDER BY batch_id, grid_row, grid_col, field_name"
    return con.execute(sql, params).fetchall()


def _remove_stale_labeled(root: Path, record_id: str, keep: Path | None) -> None:
    """同一 record 曾被改判成别的真值：把旧真值目录下的归档裁图删掉，避免训练集混入旧标签。

    Windows 大小写不敏感：目录比较按小写，避免把同目录（TOO/Too）里刚写好的文件当"旧标签"删掉。
    """
    base = root / LABELED_REL
    if not base.is_dir():
        return
    name = f"{record_id}.jpg"
    try:
        dirs = list(base.iterdir())
    except OSError:
        return
    keep_parent = str(keep.parent).lower() if keep is not None else None
    for d in dirs:
        if not d.is_dir():
            continue
        if keep_parent is not None and str(d).lower() == keep_parent:
            continue
        p = d / name
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass


def sync_batch(con: sqlite3.Connection, root: Path, batch_id: str) -> dict:
    """同步一个批次的自动交付物（CSV + 按复核值归档裁图），返回统计。"""
    rows = _decided_records(con, batch_id)
    label_dirs = label_dir_map(con)
    delivery_rows = []
    labeled_count = 0
    for r in rows:
        truth = str(r["final_value"] if r["final_value"] is not None else r["raw_ocr"] or "").strip()
        canon = canonical_of(con, r["record_id"])
        crop_src = _find_crop(root, r)
        labeled_rel = ""
        dest = None
        if crop_src and truth and truth.lower() not in ("na", "null", "none", "-", "空"):
            dirname = label_dirs.get(truth) or safe_dirname(truth)
            dest = root / LABELED_REL / dirname / f"{r['record_id']}.jpg"
            dest.parent.mkdir(parents=True, exist_ok=True)
            # 裁图源比归档新（重拆本格 / 改判后重新裁图）→ 覆盖旧归档
            try:
                need_copy = (not dest.exists()) or (crop_src.stat().st_mtime > dest.stat().st_mtime)
            except OSError:
                need_copy = not dest.exists()
            if need_copy:
                shutil.copyfile(crop_src, dest)
            labeled_rel = dest.relative_to(root).as_posix()
            labeled_count += 1
        _remove_stale_labeled(root, r["record_id"], dest)
        delivery_rows.append([
            f"{r['grid_row']}·{r['grid_col']}", r["field_name"], r["raw_ocr"],
            truth, canon, r["review_status"], labeled_rel or (crop_src.relative_to(root).as_posix() if crop_src else ""),
        ])
    csv_path = root / DELIVERY_REL / batch_id / "最终核对表.csv"
    _atomic_write_csv(csv_path, DELIVERY_HEADER, delivery_rows)
    return {"batch_id": batch_id, "rows": len(delivery_rows), "labeled_crops": labeled_count,
            "csv": csv_path.relative_to(root).as_posix()}


def _find_crop(root: Path, row: sqlite3.Row) -> Path | None:
    rel = row["crop_path"]
    candidates = []
    if rel:
        candidates.append(root / str(rel))
    candidates.append(root / "runs" / "corpus" / str(row["batch_id"]) / f"{row['record_id']}.jpg")
    for p in candidates:
        if p.exists() and p.is_file():
            return p
    return None


def sync_training(con: sqlite3.Connection, root: Path) -> dict:
    """按字段输出「真值＋字形＋裁图清单」字典与 PaddleOCR rec_gt.txt。"""
    rows = _decided_records(con, None)
    by_field: dict[str, dict[tuple[str, str], set[str]]] = defaultdict(lambda: defaultdict(set))
    crops_by_field: dict[str, dict[tuple[str, str], set[str]]] = defaultdict(lambda: defaultdict(set))
    rec_gt_rows = []
    for r in rows:
        truth = str(r["final_value"] if r["final_value"] is not None else r["raw_ocr"] or "").strip()
        if not truth or truth.lower() in ("na", "null", "none", "-", "空"):
            continue
        canon = canonical_of(con, r["record_id"]) or truth
        field = str(r["field_name"])
        raw = str(r["raw_ocr"] or "").strip()
        crop = _find_crop(root, r)
        crop_rel = crop.relative_to(root).as_posix() if crop else ""
        for glyph, source in ((raw, "rapidocr"), (truth, "human")):
            if glyph and glyph.lower() not in ("na", "null", "none", "-", "空"):
                by_field[field][(canon, glyph)].add(source)
                if crop_rel:
                    crops_by_field[field][(canon, glyph)].add(crop_rel)
        for c in _candidate_values(r["suggested_candidates"]):
            by_field[field][(canon, c)].add("vlm_or_rule")
            if crop_rel:
                crops_by_field[field][(canon, c)].add(crop_rel)
        if crop_rel:
            # 数字格备注噪声（如裁图「粘：3」、复核值确认了系统提取的「3」）：
            # rec 训练标签用 raw_ocr 保图文一致，否则模型把带备注的图硬对到纯数字
            gt_label = truth
            if (str(r["field_type"] or "") == "number"
                    and r["rule_value"] is not None
                    and truth == str(r["rule_value"])
                    and str(r["raw_ocr"] or "").strip() not in ("", truth)):
                gt_label = str(r["raw_ocr"] or "").strip()
            rec_gt_rows.append([crop_rel, gt_label])

    field_files = []
    for field, groups in by_field.items():
        out_rows = []
        for (canon, glyph), sources in sorted(groups.items()):
            crops = sorted(crops_by_field[field].get((canon, glyph), set()))
            out_rows.append([canon, glyph, "/".join(sorted(sources)), len(crops), ";".join(crops[:20])])
        p = root / TRAINING_REL / safe_dirname(field) / "字形字典.csv"
        _atomic_write_csv(p, GLYPH_HEADER, out_rows)
        field_files.append(p.relative_to(root).as_posix())

    gt_path = root / TRAINING_REL / "rec_gt.txt"
    gt_path.parent.mkdir(parents=True, exist_ok=True)
    with open(gt_path, "w", encoding="utf-8") as f:
        for crop_rel, truth in rec_gt_rows:
            f.write(f"{crop_rel}\t{truth}\n")
    return {"fields": field_files, "rec_gt": gt_path.relative_to(root).as_posix(),
            "samples": len(rec_gt_rows)}


def _candidate_values(raw_json) -> list[str]:
    try:
        arr = json.loads(raw_json or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(arr, list):
        return []
    out = []
    for c in arr:
        if isinstance(c, dict) and c.get("value") is not None:
            out.append(str(c["value"]).strip())
    return [v for v in out if v]
