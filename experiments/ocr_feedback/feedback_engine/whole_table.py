"""Whole-table batch annotation support (hard production record tables).

Reads a golden xlsx (read-only), aligns rows to batch records by (新片投产,返工投产)
signature, and builds a dry-run plan for confirm/submit/supersede via review.decide().
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .errors import FeedbackError

# Hard-table record field -> default golden column (1-based index in sheet).
# Based on golden 11月加硬生产记录表.xlsx layout (row 3/4 headers).
HARD_GOLDEN_COLMAP = {
    "订单编号": 2,      # B
    "镜片种类": 3,      # C
    "加工要求": 5,      # E
    "新片投产": 6,      # F
    "返工投产": 7,      # G
    "旋涂": 10,         # J
    "打底": 11,         # K
    "加硬合格": 13,     # M
    "垃圾点": 15,       # O
    "加硬报废": 17,     # Q
    "返工退膜": 18,     # R
    "留片": 19,         # S
    "送一部事检不良": 20, # T
    # "备注": None,     # golden has no obvious 备注 column; omit by default
}

# Photo row -> golden row offset per 维护说明: golden group row N <-> photo row N+4.
PHOTO_TO_GOLDEN_OFFSET = 4


def _norm_sig(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        # keep .5 etc
        s = str(v)
        if s.endswith(".0"):
            s = s[:-2]
        return s
    s = str(v).strip()
    if s == "":
        return ""
    # normalize numeric strings
    try:
        f = float(s)
        if f.is_integer():
            return str(int(f))
        return str(f)
    except Exception:
        return s


def _cell_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        s = str(v)
        if s.endswith(".0"):
            s = s[:-2]
        return s
    return str(v).strip()


def load_golden_rows(xlsx_path: Path, sheet_name: str, group: str, colmap: dict[str, int] | None = None) -> dict:
    try:
        from openpyxl import load_workbook
    except Exception as exc:
        raise FeedbackError("INTERNAL", f"openpyxl 不可用：{exc}", {}) from exc
    p = Path(xlsx_path)
    if not p.is_file():
        raise FeedbackError("IMAGE_NOT_FOUND", f"成品 xlsx 不存在：{p}", {"path": str(p)})
    wb = load_workbook(str(p), data_only=True)
    if sheet_name not in wb.sheetnames:
        raise FeedbackError("VALIDATION_ERROR", f"sheet 不存在：{sheet_name}", {"sheet": sheet_name, "available": wb.sheetnames})
    ws = wb[sheet_name]
    colmap = dict(colmap or HARD_GOLDEN_COLMAP)

    # find group marker row in col A
    group = str(group).strip()
    start = None
    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, min_col=1, max_col=1):
        cell = row[0]
        v = cell.value
        if isinstance(v, str) and v.strip() == group:
            start = cell.row
            break
        if v == group:
            start = cell.row
            break
    if start is None:
        raise FeedbackError("VALIDATION_ERROR", f"未找到组标记：{group}", {"group": group, "sheet": sheet_name})

    # collect data rows until next group marker or empty stretch
    groups = {"A", "B", "C", "D", "E", "F"}
    rows = []
    empty_run = 0
    for r in range(start, min(ws.max_row + 1, start + 80)):
        a = ws.cell(r, 1).value
        a_txt = str(a).strip() if a is not None else ""
        # stop if we hit another group marker (not the first)
        if r != start and a_txt in groups:
            break
        # detect data row: has any of key columns
        b = ws.cell(r, 2).value
        c = ws.cell(r, 3).value
        e = ws.cell(r, 5).value
        f = ws.cell(r, 6).value
        m = ws.cell(r, 13).value
        has_data = any(v is not None and str(v).strip() != "" for v in (b, c, e, f, m))
        if not has_data:
            empty_run += 1
            if empty_run >= 3:
                break
            continue
        empty_run = 0
        item = {"golden_row": r, "group": group}
        for field, col in colmap.items():
            item[field] = _cell_text(ws.cell(r, col).value)
        item["_sig"] = (_norm_sig(ws.cell(r, 6).value), _norm_sig(ws.cell(r, 7).value))
        rows.append(item)

    return {
        "sheet": sheet_name,
        "group": group,
        "start_row": start,
        "rows": rows,
        "colmap": colmap,
        "sheets": wb.sheetnames,
        "xlsx_name": p.name,
    }


def write_golden_candidate(
    con,
    record_id: str,
    value,
    ref: str,
    sig_match: bool = False,
) -> dict:
    """golden 整表标注只写候选，不落 final_value、不改决策状态。

    原因（2026-12-24 核验）：同一张照片（sha256 一致）的人工核对真值与 golden
    自动标注有 77/105 格不一致——golden 表与照片存在系统性行列错位。golden 值若
    直接落 final_value，会同时污染真值、纠错记忆与训练导出；现在只作「仅参考」
    候选，由人工逐格确认。
    """
    row = con.execute(
        "SELECT suggested_candidates, raw_ocr, final_value, review_status FROM review_records WHERE record_id=?",
        (record_id,),
    ).fetchone()
    if row is None:
        raise FeedbackError("RECORD_NOT_FOUND", f"记录不存在：{record_id}", {"record_id": record_id})
    try:
        cands = json.loads(row["suggested_candidates"] or "[]")
        if not isinstance(cands, list):
            cands = []
    except (TypeError, ValueError):
        cands = []
    gtxt = "" if value is None else str(value).strip()
    cands = [
        c for c in cands
        if not (isinstance(c, dict) and str(c.get("source", "")).startswith("golden:"))
    ]
    cands.append({
        "source": ref,
        "value": gtxt,
        "score": 0.9 if sig_match else 0.4,
        "note": "golden 整表自动标注，仅参考（可能行列错位，需人工确认）",
        "sig_match": bool(sig_match),
    })
    con.execute(
        "UPDATE review_records SET suggested_candidates=? WHERE record_id=?",
        (json.dumps(cands, ensure_ascii=False), record_id),
    )
    return {
        "record_id": record_id,
        "ok": True,
        "review_status": row["review_status"],
        "final_value": row["final_value"],
        "candidate": gtxt,
        "sig_match": bool(sig_match),
        "mode": "candidate_only",
    }


def build_plan(con, batch_id: str, golden: dict, *, only_diff: bool = False, include_decided: bool = True) -> dict:
    """Build a dry-run plan. Does not write."""
    colmap = golden.get("colmap") or HARD_GOLDEN_COLMAP
    golden_rows = golden.get("rows") or []

    # collect batch records grouped by grid_row
    q = "SELECT * FROM review_records WHERE batch_id=? ORDER BY grid_row, grid_col, field_name"
    recs = con.execute(q, (batch_id,)).fetchall()
    if not recs:
        raise FeedbackError("BATCH_NOT_FOUND", f"批次无记录：{batch_id}", {"batch_id": batch_id})

    by_row: dict[int, dict[str, dict]] = {}
    row_status: dict[int, str] = {}
    for r in recs:
        gr = int(r["grid_row"])
        by_row.setdefault(gr, {})[r["field_name"]] = dict(r)
    # determine photo data rows (those that have any mapped field)
    photo_rows = sorted(by_row.keys())

    # alignment by signature (新片投产, 返工投产)
    def rec_sig(gr):
        row = by_row.get(gr, {})

        def _sig_of(field):
            rec = row.get(field, {})
            for key in ("final_value", "raw_ocr", "original_value"):
                val = rec.get(key)
                if val is not None and str(val).strip() != "":
                    return _norm_sig(val)
            return ""

        return (_sig_of("新片投产"), _sig_of("返工投产"))

    golden_sigs = [tuple(r.get("_sig") or ("", "")) for r in golden_rows]
    photo_sigs = [(gr, rec_sig(gr)) for gr in photo_rows]

    # 严格签名对齐（2026-12-26）：
    # 实测 27/E 批次签名匹配行 82/83 与人工真值一致；而位置兜底在 29/E 批次
    # 20 行全部落错（77/105 格不一致）。因此彻底删除静默位置兜底：
    # - signature：锚点行签名完全一致，置信度 1.0，可批量标注；
    # - anchor：位于两个签名锚点之间且行偏移一致，置信度 0.7，只写候选；
    # - unaligned / conflict：阻断，不写任何值。
    golden_sigs = [tuple(r.get("_sig") or ("", "")) for r in golden_rows]
    photo_sigs = [(gr, rec_sig(gr)) for gr in photo_rows]

    mapping = []
    warnings = []
    used_photo: set[int] = set()
    for gi, g in enumerate(golden_rows):
        gsig = tuple(g.get("_sig") or ("", ""))
        match = None
        if gsig != ("", ""):
            for gr, psig in photo_sigs:
                if gr in used_photo:
                    continue
                if psig == gsig:
                    match = (gr, psig)
                    break
        if match is not None:
            used_photo.add(match[0])
        mapping.append({
            "golden_index": gi,
            "golden_row": g["golden_row"],
            "golden": {k: g.get(k, "") for k in colmap.keys()},
            "sig": gsig,
            "grid_row": match[0] if match else None,
            "photo_sig": match[1] if match else None,
            "sig_match": bool(match),
            "alignment": "signature" if match else "unaligned",
            "confidence": 1.0 if match else 0.0,
        })

    # 锚点区间补行：两锚点 golden_index / grid_row 顺序一致且偏移恒定时，
    # 为区间内未匹配行给出 anchor 对齐（仍不可直接落真值，只作候选）。
    anchors = [(m["golden_index"], m["grid_row"], m) for m in mapping if m["alignment"] == "signature"]
    for (a_gi, a_gr, _a), (b_gi, b_gr, _b) in zip(anchors, anchors[1:]):
        gap = b_gi - a_gi
        if gap <= 1 or (b_gr - a_gr) != gap:
            continue
        golden_by_index = {m["golden_index"]: m for m in mapping}
        photo_by_row = {gr: sig for gr, sig in photo_sigs}
        for k in range(1, gap):
            gi_mid = a_gi + k
            gr_mid = a_gr + k
            m = golden_by_index.get(gi_mid)
            if m is None or m["grid_row"] is not None or gr_mid not in photo_by_row:
                continue
            m["grid_row"] = gr_mid
            m["photo_sig"] = photo_by_row[gr_mid]
            m["alignment"] = "anchor"
            m["confidence"] = 0.7
            used_photo.add(gr_mid)
            warnings.append({
                "golden_row": m["golden_row"], "grid_row": gr_mid,
                "message": "锚点区间推定对齐，仅作候选，需人工确认",
            })

    # 冲突检测：同一照片行被多个 golden 行占用 → 全部阻断
    claimed: dict[int, list[dict]] = {}
    for m in mapping:
        if m["grid_row"] is not None:
            claimed.setdefault(m["grid_row"], []).append(m)
    for gr, entries in claimed.items():
        if len(entries) > 1:
            for m in entries:
                m["alignment"] = "conflict"
                m["confidence"] = 0.0
                m["sig_match"] = False
                warnings.append({"golden_row": m["golden_row"], "grid_row": gr, "message": "对齐冲突，已阻断"})

    for m in mapping:
        if m["alignment"] == "unaligned":
            warnings.append({"golden_row": m["golden_row"], "sig": m["sig"], "message": "无法按签名对齐，已阻断"})
        m["applyable"] = m["alignment"] == "signature" and m["sig_match"]

    # build diffs
    items = []
    stats = {"confirm": 0, "submit": 0, "supersede": 0, "noop": 0, "missing": 0, "unaligned": 0}
    for m in mapping:
        gr = m["grid_row"]
        if gr is None:
            stats["unaligned"] += 1
            items.append({
                "grid_row": None, "golden_row": m["golden_row"], "field_name": "",
                "golden_value": "", "current_value": None, "status": None,
                "action": "blocked_unaligned", "record_id": None, "sig_match": False,
                "alignment": m["alignment"], "confidence": 0.0, "applyable": False,
            })
            continue
        rowrecs = by_row.get(gr, {})
        for field, gval in m["golden"].items():
            rec = rowrecs.get(field)
            gtxt = "" if gval is None else str(gval).strip()
            if rec is None:
                stats["missing"] += 1
                items.append({
                    "grid_row": gr, "golden_row": m["golden_row"], "field_name": field,
                    "golden_value": gtxt, "current_value": None, "status": None,
                    "action": "missing_record", "record_id": None, "sig_match": m["sig_match"],
                    "alignment": m["alignment"], "confidence": m["confidence"], "applyable": False,
                })
                continue
            cur = rec["final_value"] if rec["final_value"] is not None else ""
            same = str(cur).strip() == gtxt
            if same:
                action = "noop"
                stats["noop"] += 1
            elif rec["review_status"] == "pending":
                # if golden equals current final (usually same as original) -> confirm; else submit
                # same==False means different
                action = "submit"
                stats["submit"] += 1
            else:
                action = "supersede_submit"
                stats["supersede"] += 1
            ref = f"golden:{golden.get('xlsx_name','')}/{golden.get('sheet','')}/第{m['golden_row']}行"
            items.append({
                "grid_row": gr,
                "golden_row": m["golden_row"],
                "field_name": field,
                "golden_value": gtxt,
                "value": gtxt,
                "current_value": rec["final_value"],
                "raw_ocr": rec["raw_ocr"],
                "review_status": rec["review_status"],
                "action": action,
                "supersede": action == "supersede_submit",
                "candidate_ref": ref,
                "record_id": rec["record_id"],
                "sig_match": m["sig_match"],
                "alignment": m["alignment"],
                "confidence": m["confidence"],
                "applyable": bool(m["applyable"] and action in ("confirm", "submit", "supersede_submit")),
            })
    # A pending record whose value already equals golden should be confirm, not submit
    for it in items:
        if it["action"] == "submit" and it.get("review_status") == "pending":
            # current != golden => submit is right. but if equal would be noop.
            pass
    # Also add "confirm" action for pending where equal? spec says: "待 confirm：pending 且 当前值==成品值 -> decide(confirm)"
    # My noop currently includes pending-equal; split that.
    fixed = []
    for it in items:
        if it["action"] == "noop" and it.get("review_status") == "pending":
            it["action"] = "confirm"
            stats["noop"] -= 1
            stats["confirm"] += 1
        fixed.append(it)
    items = fixed

    diffs = [it for it in items if it["action"] not in ("noop",)]
    ready_diffs = [it for it in diffs if it.get("applyable")]
    blocked_diffs = [it for it in diffs if not it.get("applyable")]
    return {
        "batch_id": batch_id,
        "sheet": golden.get("sheet"),
        "group": golden.get("group"),
        "colmap": colmap,
        "golden_rows": len(golden_rows),
        "photo_rows": len(photo_rows),
        "mapped_rows": sum(1 for m in mapping if m["grid_row"] is not None),
        "signature_rows": sum(1 for m in mapping if m["alignment"] == "signature"),
        "anchor_rows": sum(1 for m in mapping if m["alignment"] == "anchor"),
        "ready_count": len(ready_diffs),
        "blocked_count": len(blocked_diffs),
        "sample": ready_diffs[:10],
        "warnings": warnings,
        "mapping": [{k: v for k, v in m.items() if k != "golden"} for m in mapping],
        "stats": stats,
        "items": diffs if only_diff else items,
        "diff_count": len(ready_diffs),
        "total_diff_count": len(diffs),
    }
