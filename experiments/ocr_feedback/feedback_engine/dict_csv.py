"""Dictionary candidate generation + approval workflow (WebUI dict page).

Implements 交接文档_词典管理WebUI.md:
- auto-generate candidates from manual submit / adopt_candidate decisions
- ambiguity detection (same normalized OCR raw -> different truths)
- manual approval only; writes production CSV (UTF-8 BOM, 5 cols) with backup
- runs recognize.py --selftest and rolls back on failure
- copies production CSV to skill copy after success
- reloads abbr_map to verify the mapping is actually consumed

No hardcoded category strings: category constants are imported from abbr_map.py.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import io
import json
import os
import re as _re
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .db import db_error, now_iso, transaction
from .errors import FeedbackError
from .paths import resolve_under_root

TZ = timezone(timedelta(hours=8))

# Fields that may produce dict candidates (display names as stored in records).
FIELD_ALIASES = {
    "加工要求": "加工要求",
    "镜片种类": "镜片种类",
    "镀片种类": "镜片种类",
    "品名": "镜片种类",
    "订单编号": "订单编号",
    "订单号": "订单编号",
    "uv": "UV",
    "uv相关": "UV",
    "uv截止": "UV",
    "uv截止波长": "UV",
}
DICT_FIELDS = {"加工要求", "镜片种类", "UV", "订单编号"}

AMBIGUOUS_CATEGORY = "待人工判断·多值歧义"
# 非硬映射类别：不写 CSV / 不进 abbr_map / 不跑 selftest，批准后只存在于库中供复核建议
ORDER_SPECIAL_CATEGORY = "订单编号·特殊词映射"      # 车房 / 订单要 / JOP*+数字 模式等
SPECIAL_NULL_CATEGORY = "特殊字典·空值等价"          # "-" / "--" / null / 空 → 一律等价空
RUNTIME_REQ_CATEGORY = "加工要求·实时新增"           # 实时加字典的新加工要求值（非硬映射，不改生产闭集）
LENS_MANUAL_CATEGORY = "镜片种类·人工确认"           # 人工确认但不在生产闭集的镜片映射（库内生效）
UV_MANUAL_CATEGORY = "UV·人工确认"
OTHER_MANUAL_CATEGORY = "其他·人工确认"
NON_HARD_CATEGORIES = {
    ORDER_SPECIAL_CATEGORY, SPECIAL_NULL_CATEGORY, RUNTIME_REQ_CATEGORY,
    LENS_MANUAL_CATEGORY, UV_MANUAL_CATEGORY, OTHER_MANUAL_CATEGORY, AMBIGUOUS_CATEGORY,
}
SPECIAL_NULL_TRUTH = "空"
SKILL_CSV_REL = Path(".workbuddy/skills/加硬表识别/data/领域映射表.csv")
PROD_CSV_REL = Path("production/加硬表识别/data/领域映射表.csv")
RECOGNIZE_REL = Path("production/加硬表识别/scripts/recognize.py")
ABBR_MAP_REL = Path("production/加硬表识别/scripts/abbr_map.py")
EMPTY_PKGS_REL = Path("runs/empty_pkgs")


def _norm_raw(s: str) -> str:
    # Spec: lower + 去首尾空格后
    return str(s or "").strip().lower()


# 加工要求强约束（2026-12-26 业务确认）：
# 工艺本体只会是英文大写缩写（EMI/EI/PSH/PHC/PEMI/PSHHT/SHHT/HCT…），
# 允许带颜色/形状/膜色中文前后缀（蓝PEMI、凸PEMI、PEMI防雾、SHHT 防滑膜），
# 但合法真值绝不含数字；「22」「当122」「21-2」是 EI/EMI/PEMI 的歧义 OCR 字形，
# 不能作为任何全局映射的键，也不能自动填充。
REQUIREMENT_HEADER_TOKENS = {"加工要求", "完成", "检验结果"}
REQUIREMENT_DIGIT_RE = _re.compile(r"\d")


def is_valid_requirement_value(value) -> bool:
    """加工要求真值合法性：空值等价合法；其余须含英文大写缩写且不含数字、非表头词。

    2026-12-28：作业员还会写膜层/颜色描述（如 凸蓝膜、防雾膜）→ 纯描述词也算合法。
    """
    v = str(value if value is not None else "").strip()
    if not v or v.lower() in NULL_EQUIVALENTS:
        return True
    if v in REQUIREMENT_HEADER_TOKENS or any(ch.isdigit() for ch in v):
        return False
    if _re.search(r"[A-Z]", v):
        return True
    try:
        from . import recognition_rules as _rr  # noqa: PLC0415
        ref = set(_rr.DEFAULT_COATING_CHARS) | set("".join(_rr.DEFAULT_COLOR_WORDS))
        cn = [ch for ch in v if "\u4e00" <= ch <= "\u9fff"]
        return bool(cn) and len(cn) == len(v) and all(ch in ref for ch in cn)
    except Exception:  # noqa: BLE001
        return False


def is_ambiguous_requirement_ocr(raw_ocr) -> bool:
    """含数字的加工要求 OCR 串属于歧义字形，禁止生成自动映射/记忆候选。"""
    return bool(REQUIREMENT_DIGIT_RE.search(str(raw_ocr or "")))


def _json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _parse_json(text, default):
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _new_id(prefix: str, *parts: str) -> str:
    h = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{h}"


def load_abbr_map(project_root: Path):
    """Import production abbr_map.py from source path (no hardcoded categories)."""
    path = Path(project_root) / ABBR_MAP_REL
    if not path.is_file():
        raise FeedbackError("ROOT_NOT_FOUND", f"缺少 abbr_map.py：{path}", {"path": str(path)})
    name = f"_ocrhc_abbr_map_{hashlib.md5(str(path).encode()).hexdigest()}"
    # Remove cached module so reload sees latest CSV.
    sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise FeedbackError("INTERNAL", f"无法加载 abbr_map：{path}", {"path": str(path)})
    mod = importlib.util.module_from_spec(spec)
    # abbr_map reads CSV relative to its own file; no DSH_OCR_PKGS needed.
    spec.loader.exec_module(mod)
    return mod


def _category_sets(abbr) -> dict:
    return {
        "req": tuple(abbr._CAT_REQ),
        "lens_tail": tuple(abbr._CAT_LENS_TAIL),
        "whole": tuple(abbr._CAT_WHOLE),
        "uv": tuple(abbr._CAT_UV),
        "req_extra": tuple(abbr._CAT_REQ_EXTRA),
    }


def _all_hard_categories(abbr) -> set[str]:
    cats = _category_sets(abbr)
    out = set()
    for v in cats.values():
        out.update(v)
    return out


def _canonical_field(field_name: str) -> str | None:
    key = str(field_name or "").strip().lower()
    if key in FIELD_ALIASES:
        return FIELD_ALIASES[key]
    # direct Chinese names
    if field_name in DICT_FIELDS:
        return field_name
    return None


def _truth_is_closed_req(truth: str, abbr) -> bool:
    t = str(truth or "").strip()
    if not t:
        return False
    real = {str(x).strip() for x in getattr(abbr, "REQ_REAL", [])}
    if t in real:
        return True
    # also accept values present as canonical values in GOLD_REQ
    gold_vals = {str(v).strip() for v in getattr(abbr, "GOLD_REQ", {}).values()}
    return t in gold_vals


def _truth_is_closed_uv(truth: str, abbr) -> bool:
    t = str(truth or "").strip()
    if not t:
        return False
    uv_vals = {str(v).strip() for v in getattr(abbr, "UV_CANON", {}).values()}
    uv_vals.update(str(v).strip() for v in getattr(abbr, "UV_CANON", {}).keys())
    return t in uv_vals


def _truth_is_closed_lens(truth: str, abbr) -> bool:
    t = str(truth or "").strip()
    if not t:
        return False
    # Lens truths must resolve to a canonical value in the production closed set.
    # `norm_lens()` can return `ok=True` for an arbitrary value after a newly
    # approved raw->truth mapping has been added; accepting that would let a
    # bad correction validate itself and poison the hard dictionary.
    whole_vals = {str(v).strip() for v in getattr(abbr, "GOLD_WHOLE", {}).values()}
    lens_vals = {str(v).strip() for v in getattr(abbr, "GOLD_LENS", {}).values()}
    canonical_values = whole_vals | lens_vals
    if t in canonical_values:
        return True
    try:
        norm, ok = abbr.norm_lens(t)
    except Exception:
        return False
    return bool(ok and str(norm).strip() in canonical_values)


def suggest_category_and_check(field_name: str, ocr_raw: str, truth: str, abbr) -> dict:
    """Return {category, ambiguous, reason, truth_ok, field}."""
    field = _canonical_field(field_name)
    cats = _category_sets(abbr)
    raw = str(ocr_raw or "").strip()
    t = str(truth or "").strip()
    if field == "加工要求":
        category = cats["req"][1] if len(cats["req"]) > 1 else cats["req"][0]
        truth_ok = _truth_is_closed_req(t, abbr)
        if not truth_ok:
            return {
                "field": field,
                "category": AMBIGUOUS_CATEGORY,
                "ambiguous": True,
                "truth_ok": False,
                "reason": f"truth 不在加工要求闭集：{t!r}",
            }
        return {"field": field, "category": category, "ambiguous": False, "truth_ok": True, "reason": ""}
    if field == "镜片种类":
        has_refr = bool(__import__("re").search(r"1[.,]?\d{2,3}", raw))
        category = (cats["whole"][1] if len(cats["whole"]) > 1 else cats["whole"][0]) if has_refr else cats["lens_tail"][0]
        truth_ok = _truth_is_closed_lens(t, abbr)
        if not truth_ok:
            return {
                "field": field,
                "category": AMBIGUOUS_CATEGORY,
                "ambiguous": True,
                "truth_ok": False,
                "reason": f"truth 不能被镜片种类闭集/规范化确认：{t!r}",
            }
        return {"field": field, "category": category, "ambiguous": False, "truth_ok": True, "reason": ""}
    if field == "UV":
        category = cats["uv"][0]
        truth_ok = _truth_is_closed_uv(t, abbr)
        if not truth_ok:
            return {
                "field": field,
                "category": AMBIGUOUS_CATEGORY,
                "ambiguous": True,
                "truth_ok": False,
                "reason": f"truth 不在 UV 闭集：{t!r}",
            }
        return {"field": field, "category": category, "ambiguous": False, "truth_ok": True, "reason": ""}
    if field == "订单编号":
        # 订单编号非闭集：特殊词（车房/订单要）与模式规则（JOP*+数字）truth 任意非空即可
        return {"field": field, "category": ORDER_SPECIAL_CATEGORY, "ambiguous": False, "truth_ok": bool(t), "reason": ""}
    return {"field": field, "category": AMBIGUOUS_CATEGORY, "ambiguous": True, "truth_ok": False, "reason": "字段不支持词典候选"}


def _csv_has_mapping(csv_path: Path, category: str, ocr_raw: str) -> bool:
    if not csv_path.is_file():
        return False
    raw_norm = _norm_raw(ocr_raw)
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if str(row.get("类别") or "").strip() == category and _norm_raw(row.get("OCR串") or "") == raw_norm:
                return True
    return False


def _csv_truth_of(csv_path: Path, category: str, ocr_raw: str) -> str | None:
    """返回 CSV 中同类别同 OCR 串行的规范值；不存在返回 None。"""
    if not csv_path.is_file():
        return None
    raw_norm = _norm_raw(ocr_raw)
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if str(row.get("类别") or "").strip() == category and _norm_raw(row.get("OCR串") or "") == raw_norm:
                return str(row.get("规范值") or "").strip()
    return None


def _candidate_row_to_dict(row: sqlite3.Row) -> dict:
    evidence = _parse_json(row["evidence_json"], {})
    return {
        "candidate_id": row["candidate_id"],
        "record_id": row["record_id"],
        "batch_id": row["batch_id"],
        "field_name": row["field_name"],
        "ocr_raw": row["ocr_raw"],
        "truth": row["truth"],
        "suggested_category": row["suggested_category"],
        "status": row["status"],
        "evidence": evidence,
        "decision_source": row["decision_source"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "reviewer": row["reviewer"],
        "approved_at": row["approved_at"],
        "rejected_at": row["rejected_at"],
        "reject_reason": row["reject_reason"],
        "csv_backup_path": row["csv_backup_path"],
        "selftest_result": _parse_json(row["selftest_result"], None),
        "note": row["note"],
    }


def dict_bucket_of(status: str) -> str:
    """词典页三大分组：待处理 / 整理好 / 已删除。"""
    s = str(status or "").lower()
    if s in ("pending", "ambiguous"):
        return "pending"
    if s == "approved":
        return "ready"
    return "deleted"


def dict_field_of(field_name: str) -> str:
    """词典页字段种类归并（含特殊空值等价）。"""
    f = _canonical_field(field_name)
    if f:
        return f
    s = str(field_name or "").strip()
    if s in ("特殊", "特殊（空值等价）") or (s and SPECIAL_NULL_CATEGORY in s):
        return "特殊"
    return "其他"


def list_dict_candidates(
    con: sqlite3.Connection,
    status: str | None = None,
    *,
    bucket: str | None = None,
    field: str | None = None,
    q: str | None = None,
    limit: int = 2000,
) -> dict:
    """支持词典页按 待处理/整理好/已删除 分组、按字段种类筛选、关键词查找。"""
    rows = con.execute(
        "SELECT * FROM dict_csv_candidates ORDER BY updated_at DESC, candidate_id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    counts = {s: 0 for s in ("pending", "approved", "rejected", "ambiguous")}
    for r in con.execute("SELECT status, COUNT(*) AS n FROM dict_csv_candidates GROUP BY status").fetchall():
        counts[r["status"]] = r["n"]
    bucket_counts = {"pending": 0, "ready": 0, "deleted": 0, "all": len(rows)}
    field_counts: dict[str, int] = {}
    for r in rows:
        b = dict_bucket_of(r["status"])
        bucket_counts[b] += 1
        if not bucket or bucket == "all" or b == bucket:
            f = dict_field_of(r["field_name"])
            field_counts[f] = field_counts.get(f, 0) + 1

    kw = str(q or "").strip().lower()
    status_f = str(status or "").strip().lower() or None
    bucket_f = str(bucket or "").strip().lower() or None
    field_f = str(field or "").strip() or None
    filtered = []
    for r in rows:
        if status_f and str(r["status"]).lower() != status_f:
            continue
        if bucket_f and bucket_f != "all" and dict_bucket_of(r["status"]) != bucket_f:
            continue
        if field_f and field_f != "全部" and dict_field_of(r["field_name"]) != field_f:
            continue
        if kw:
            hay = " ".join(str(r[k] or "") for k in ("ocr_raw", "truth", "note", "suggested_category", "field_name"))
            if kw not in hay.lower():
                continue
        filtered.append(r)
    return {
        "items": [_candidate_row_to_dict(r) for r in filtered],
        "counts": counts,
        "bucket_counts": bucket_counts,
        "field_counts": field_counts,
        "total": sum(counts.values()),
    }


def get_dict_candidate(con: sqlite3.Connection, candidate_id: str) -> dict:
    row = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id = ?", (candidate_id,)).fetchone()
    if row is None:
        raise FeedbackError("CANDIDATE_NOT_FOUND", f"词典候选不存在：{candidate_id}", {"candidate_id": candidate_id})
    return _candidate_row_to_dict(row)


def _find_conflict(con: sqlite3.Connection, category: str, ocr_raw_norm: str, truth: str, *, exclude_id: str | None = None):
    q = """SELECT candidate_id, truth, status FROM dict_csv_candidates
           WHERE suggested_category = ? AND ocr_raw_norm = ?"""
    params = [category, ocr_raw_norm]
    if exclude_id:
        q += " AND candidate_id <> ?"
        params.append(exclude_id)
    rows = con.execute(q, params).fetchall()
    conflicts = [r for r in rows if str(r["truth"]) != str(truth)]
    return rows, conflicts


def generate_from_decision(con: sqlite3.Connection, project_root: Path, record_id: str, decision: dict) -> dict | None:
    """Generate a dict candidate from a committed decision. Never raises."""
    try:
        row = con.execute(
            """SELECT r.*, i.kind AS image_kind
               FROM review_records r JOIN images i ON i.image_id=r.image_id
               WHERE r.record_id=?""",
            (record_id,),
        ).fetchone()
        if row is None:
            return None
        action = str(decision.get("action") or "")
        # Whole-table golden apply should not pollute dict learning.
        cand_ref = str(decision.get("candidate_source") or decision.get("candidate_ref") or "")
        if cand_ref.startswith("golden:"):
            return {"created": False, "reason": "golden_apply_skipped"}
        # 所有生效决策都沉淀映射：
        # - 改值 / 采纳候选 / 幂等确认 / 首次确认（订单编号、加工要求、镜片种类“第一次出现就加字典”）
        is_manual_submit = action == "manual_input" and row["review_status"] == "corrected"
        is_adopt = action == "adopt_candidate" and row["review_status"] == "corrected"
        is_idempotent_confirm = action == "confirm" and row["review_status"] == "confirmed"
        is_first_confirm = action == "confirm" and row["review_status"] == "pending"
        if not (is_manual_submit or is_adopt or is_idempotent_confirm or is_first_confirm):
            # keep-original/skip/reject: no dict learning
            return None
        field = _canonical_field(row["field_name"])
        if field is None:
            return None  # 镀膜工号/检验工号/炉号/数字列：不做字典映射
        raw_ocr = str(row["raw_ocr"] or "").strip()
        truth = str(row["final_value"] or "").strip()
        # 含数字的加工要求 OCR 串（22 / 当122 / 21-2）是多种工艺的歧义字形，
        # 任何单值全局映射都会静默造错：不生成候选，也不标 ambiguous 供自动套用。
        if field == "加工要求" and is_ambiguous_requirement_ocr(raw_ocr):
            return {"created": False, "reason": "ambiguous_digit_ocr"}
        if field == "加工要求" and not is_valid_requirement_value(truth):
            return {"created": False, "reason": "invalid_requirement_value"}
        if not raw_ocr or not truth or raw_ocr == truth:
            return None
        # 空格 / '-' / 斜线划掉由「特殊字典·空值等价」统一处理，不进字段映射
        if raw_ocr.lower() in NULL_EQUIVALENTS or truth.lower() in NULL_EQUIVALENTS:
            return None

        abbr = load_abbr_map(project_root)
        suggestion = suggest_category_and_check(row["field_name"], raw_ocr, truth, abbr)
        category = suggestion["category"]
        ocr_raw_norm = _norm_raw(raw_ocr)

        # Idempotency: same (category, normalized ocr_raw) existing as candidate or in CSV.
        existing = con.execute(
            """SELECT candidate_id, status, truth FROM dict_csv_candidates
               WHERE suggested_category=? AND ocr_raw_norm=?""",
            (category, ocr_raw_norm),
        ).fetchall()
        csv_path = Path(project_root) / PROD_CSV_REL
        in_csv = _csv_has_mapping(csv_path, category, raw_ocr)
        if in_csv:
            return {"created": False, "reason": "already_in_csv", "category": category, "ocr_raw": raw_ocr}
        if existing:
            # if same truth exists, idempotent no-op; if different truth exists, mark conflicts ambiguous
            same = [r for r in existing if str(r["truth"]) == truth]
            diff = [r for r in existing if str(r["truth"]) != truth]
            if diff:
                now = now_iso()
                for r in existing:
                    if r["status"] in ("pending", "approved"):
                        con.execute(
                            "UPDATE dict_csv_candidates SET status='ambiguous', updated_at=?, note=? WHERE candidate_id=?",
                            (now, f"冲突：同一OCR串出现不同 truth（已有={r['truth']!r} 新={truth!r}）", r["candidate_id"]),
                        )
                # create an ambiguous record for this truth too if missing
                if not same:
                    _insert_candidate(con, project_root, row, raw_ocr, truth, category, ocr_raw_norm, decision, suggestion,
                                      force_status="ambiguous", note=f"冲突：同一OCR串出现不同 truth（已有={[r['truth'] for r in diff]!r}）")
                return {"created": False, "reason": "conflict_marked_ambiguous", "category": category, "ocr_raw": raw_ocr}
            return {"created": False, "reason": "already_exists", "candidate_id": same[0]["candidate_id"]}

        # Ambiguity detection against other categories? spec states same ocr_raw normalized.
        # Also detect conflicts across any hard category for same normalized raw+field? Use category+raw_norm as primary key.
        # Additionally check same raw_norm in other rows of same category done above.

        status = "ambiguous" if suggestion["ambiguous"] else "pending"
        note = suggestion.get("reason") or None
        # If this exact raw exists in CSV under a different? no, category+raw checked.
        cid = _insert_candidate(con, project_root, row, raw_ocr, truth, category, ocr_raw_norm, decision, suggestion,
                                force_status=status, note=note)
        # 添加即入库（用户 2026-12-23 拍板）：非歧义候选确认后立即生效，写错可在词典页改后重新入库
        if status == "pending":
            try:
                ap = approve_candidate(con, project_root, cid, reviewer=str(decision.get("reviewer") or "webui"))
                return {"created": True, "candidate_id": cid, "status": ap["candidate"]["status"],
                        "category": category, "auto_approved": True}
            except FeedbackError as err:
                con.execute(
                    "UPDATE dict_csv_candidates SET note=? WHERE candidate_id=?",
                    (f"自动入库未完成：{err.message}", cid),
                )
                return {"created": True, "candidate_id": cid, "status": "pending",
                        "category": category, "auto_approved": False, "reason": err.message}
        return {"created": True, "candidate_id": cid, "status": status, "category": category}
    except Exception as exc:
        return {"created": False, "error": f"{type(exc).__name__}: {exc}"}


def _insert_candidate(con, project_root: Path, row, raw_ocr, truth, category, ocr_raw_norm, decision, suggestion, *, force_status, note):
    now = now_iso()
    cid = _new_id("dc", row["record_id"], category, ocr_raw_norm, truth, now)
    evidence = {
        "image_path": row["image_path"],
        "grid_row": row["grid_row"],
        "grid_col": row["grid_col"],
        "field_name": row["field_name"],
        "record_id": row["record_id"],
        "batch_id": row["batch_id"],
        "raw_ocr": raw_ocr,
        "truth": truth,
        "decision_action": decision.get("action"),
        "decision_source": decision.get("source"),
        "candidate_ref": decision.get("candidate_source"),
        "decided_at": decision.get("at") or decision.get("reviewed_at"),
        "suggestion_reason": suggestion.get("reason"),
    }
    con.execute(
        """INSERT OR IGNORE INTO dict_csv_candidates(
             candidate_id, record_id, batch_id, field_name, ocr_raw, ocr_raw_norm, truth,
             suggested_category, status, evidence_json, decision_source, created_at, updated_at, note)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (cid, row["record_id"], row["batch_id"], row["field_name"], raw_ocr, ocr_raw_norm, truth,
         category, force_status, _json(evidence), str(decision.get("action") or ""), now, now, note),
    )
    return cid


def _build_basis(ev: dict) -> str:
    src = ev.get("image_path") or ""
    row = ev.get("grid_row")
    rid = ev.get("record_id") or ""
    raw = ev.get("raw_ocr") or ""
    truth = ev.get("truth") or ""
    action = ev.get("decision_action") or ""
    src_name = action
    if action == "adopt_candidate":
        src_name = "采纳VLM候选"
    elif action == "manual_input":
        src_name = "人工修正"
    else:
        src_name = action or "人工核对"
    basis = f"{src} 第{row}行 record_id={rid}，人工核对 {raw}→{truth}（{src_name}）"
    cand_ref = ev.get("candidate_ref")
    if cand_ref:
        basis += f" 候选来源={cand_ref}"
    return basis


def _ensure_bom_csv(path: Path) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["类别", "OCR串", "规范值", "来源", "依据"])
        w.writeheader()


def _casefold_canonical_truth(csv_path: Path, truth: str) -> str:
    """大小写不敏感等价（用户 2026-12-28）：PLUS==Plus、UV==uv ——
    新写入的规范值若与表里已有规范值只差大小写，统一用已有的写法，避免出现两个规范值。"""
    t = str(truth or "").strip()
    if not t or not csv_path.exists():
        return t
    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                v = str(row.get("规范值") or "").strip()
                if v and v.lower() == t.lower():
                    return v
    except Exception:  # noqa: BLE001
        return t
    return t


def _append_csv_row(csv_path: Path, category: str, ocr_raw: str, truth: str, source: str, basis: str) -> None:
    _ensure_bom_csv(csv_path)
    truth = _casefold_canonical_truth(csv_path, truth)
    # append with utf-8-sig? no - appending to a file that already has BOM would duplicate BOM.
    # We must preserve existing BOM and append rows in utf-8.
    # So: if file exists, append using utf-8 (no BOM) but file already starts with BOM.
    # If file doesn't exist, write with BOM.
    exists = csv_path.exists() and csv_path.stat().st_size > 0
    mode = "a" if exists else "w"
    encoding = "utf-8" if exists else "utf-8-sig"
    with csv_path.open(mode, encoding=encoding, newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["类别", "OCR串", "规范值", "来源", "依据"])
        if not exists:
            w.writeheader()
        w.writerow({"类别": category, "OCR串": ocr_raw, "规范值": truth, "来源": source, "依据": basis})


def _backup_file(path: Path) -> Path:
    ts = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(path.name + f".bak-{ts}")
    shutil.copy2(path, backup)
    return backup


def _run_selftest(project_root: Path) -> dict:
    recognize = Path(project_root) / RECOGNIZE_REL
    if not recognize.is_file():
        return {"ok": False, "exit_code": 2, "stdout": "", "stderr": f"missing {recognize}"}
    empty_pkgs = Path(project_root) / EMPTY_PKGS_REL
    empty_pkgs.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["DSH_OCR_PKGS"] = str(empty_pkgs)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-B", str(recognize), "--selftest"],
        cwd=str(project_root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    ok = proc.returncode == 0 and ("60/60" in out)
    return {"ok": ok, "exit_code": proc.returncode, "output_tail": out[-2000:]}


def _verify_consumed(project_root: Path, category: str, ocr_raw: str, truth: str) -> dict:
    abbr = load_abbr_map(project_root)
    cats = _category_sets(abbr)
    key = str(ocr_raw).strip().lower()
    consumed = False
    where = None
    if category in cats["req"]:
        consumed = key in {k.lower() for k in abbr.GOLD_REQ.keys()}
        where = "GOLD_REQ"
    elif category in cats["whole"]:
        consumed = key in {k.lower() for k in abbr.GOLD_WHOLE.keys()}
        where = "GOLD_WHOLE"
    elif category in cats["lens_tail"]:
        consumed = key in {k.lower() for k in abbr.GOLD_LENS.keys()}
        where = "GOLD_LENS"
    elif category in cats["uv"]:
        consumed = key in {k.lower() for k in abbr.UV_CANON.keys()}
        where = "UV_CANON"
    elif category in cats["req_extra"]:
        # req_extra stores values into REQ_REAL
        consumed = str(truth).strip() in {str(v).strip() for v in abbr.REQ_REAL}
        where = "REQ_REAL"
    elif category == AMBIGUOUS_CATEGORY:
        consumed = True
        where = "AMBIGUOUS(not consumed)"
    else:
        return {"ok": False, "consumed": False, "where": None, "reason": f"未知类别：{category}"}
    return {"ok": consumed, "consumed": consumed, "where": where, "key": key}


def _skill_csv_path() -> Path:
    # Spec: C:/Users/Administrator/.workbuddy/skills/加硬表识别/data/领域映射表.csv
    # 相对路径会相对服务进程 CWD 解析（experiments/ocr_feedback），父目录不存在时同步静默失败——
    # 2026-12-22 实测踩坑，改为用户主目录下的绝对路径。
    return Path.home() / SKILL_CSV_REL


def approve_candidate(con: sqlite3.Connection, project_root: Path, candidate_id: str, reviewer: str = "webui") -> dict:
    row = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    if row is None:
        raise FeedbackError("CANDIDATE_NOT_FOUND", f"词典候选不存在：{candidate_id}", {"candidate_id": candidate_id})
    if row["status"] == "approved":
        return {"candidate": _candidate_row_to_dict(row), "idempotent": True, "message": "已批准"}
    if row["status"] == "ambiguous":
        raise FeedbackError(
            "INVALID_STATE_TRANSITION",
            "歧义候选不能进入硬映射批准流；只能登记到待人工判断或拒绝",
            {"candidate_id": candidate_id, "status": row["status"]},
        )
    if row["status"] not in ("pending", "rejected"):
        raise FeedbackError(
            "INVALID_STATE_TRANSITION",
            f"候选状态 {row['status']} 不可批准",
            {"candidate_id": candidate_id, "status": row["status"]},
        )

    category = row["suggested_category"]

    # 非硬映射类别（订单编号特殊词 / 空值等价）：不写 CSV、不进 abbr_map、不跑 selftest，
    # 批准后只存于库中供复核建议（suggest_from_dict 消费）。冲突检查仍然保留。
    if category in NON_HARD_CATEGORIES and category != AMBIGUOUS_CATEGORY:
        _rows, conflicts = _find_conflict(con, category, row["ocr_raw_norm"], row["truth"], exclude_id=candidate_id)
        approved_conflicts = [r for r in conflicts if r["status"] == "approved"]
        if approved_conflicts:
            now = now_iso()
            con.execute("UPDATE dict_csv_candidates SET status='ambiguous', updated_at=?, note=? WHERE candidate_id=?",
                        (now, "批准前发现已批准冲突", candidate_id))
            raise FeedbackError(
                "RECORD_PAYLOAD_CONFLICT",
                "存在已批准的同 OCR 串不同 truth 冲突，已阻止",
                {"conflicts": [{"candidate_id": r["candidate_id"], "truth": r["truth"]} for r in approved_conflicts]},
            )
        now = now_iso()
        con.execute(
            """UPDATE dict_csv_candidates
               SET status='approved', updated_at=?, reviewer=?, approved_at=?, note=?
               WHERE candidate_id=?""",
            (now, reviewer, now, "非硬映射类别（未写入CSV）", candidate_id),
        )
        row2 = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
        return {"candidate": _candidate_row_to_dict(row2), "idempotent": False, "non_hard": True}

    abbr = load_abbr_map(project_root)
    hard = _all_hard_categories(abbr)
    if category not in hard:
        raise FeedbackError(
            "VALIDATION_ERROR",
            f"类别不是可消费硬映射类别：{category}",
            {"category": category, "hard_categories": sorted(hard)},
        )

    csv_path = Path(project_root) / PROD_CSV_REL
    ocr_raw = row["ocr_raw"]
    truth = row["truth"]
    # duplicate check in CSV: same raw + same truth → 幂等直接入库；不同 truth → 冲突
    if _csv_has_mapping(csv_path, category, ocr_raw):
        csv_truth = _csv_truth_of(csv_path, category, ocr_raw)
        if csv_truth is not None and _norm_raw(csv_truth) == _norm_raw(truth):
            now = now_iso()
            con.execute(
                "UPDATE dict_csv_candidates SET status='approved', updated_at=?, reviewer=?, approved_at=?, note=? WHERE candidate_id=?",
                (now, reviewer, now, "CSV 已存在相同映射（幂等入库）", candidate_id),
            )
            row2 = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
            return {"candidate": _candidate_row_to_dict(row2), "idempotent": True, "message": "CSV 已存在相同映射，直接入库"}
        raise FeedbackError(
            "RECORD_ALREADY_DECIDED",
            f"CSV 中已存在同类别同 OCR 串但正确值不同：{category} / {ocr_raw}（CSV值={csv_truth!r}）",
            {"category": category, "ocr_raw": ocr_raw, "csv_truth": csv_truth},
        )
    # conflict detection (same norm raw, different truth) in approved candidates
    _rows, conflicts = _find_conflict(con, category, row["ocr_raw_norm"], truth, exclude_id=candidate_id)
    approved_conflicts = [r for r in conflicts if r["status"] == "approved"]
    if approved_conflicts:
        now = now_iso()
        con.execute("UPDATE dict_csv_candidates SET status='ambiguous', updated_at=?, note=? WHERE candidate_id=?",
                    (now, "批准前发现已批准冲突", candidate_id))
        raise FeedbackError(
            "RECORD_PAYLOAD_CONFLICT",
            "存在已批准的同 OCR 串不同 truth 冲突，已阻止硬映射",
            {"conflicts": [{"candidate_id": r["candidate_id"], "truth": r["truth"]} for r in approved_conflicts]},
        )

    evidence = _parse_json(row["evidence_json"], {})
    source = evidence.get("image_path") or ""
    basis = _build_basis(evidence)
    backup = _backup_file(csv_path)

    try:
        _append_csv_row(csv_path, category, ocr_raw, truth, source, basis)
    except Exception as exc:
        # restore backup just in case
        shutil.copy2(backup, csv_path)
        raise FeedbackError("IO_ERROR", f"写入 CSV 失败：{exc}", {"path": str(csv_path)}) from exc

    # selftest gate
    selftest = _run_selftest(project_root)
    audit = {"selftest": selftest, "backup": str(backup), "csv": str(csv_path), "at": now_iso()}

    def _rollback(reason: str):
        shutil.copy2(backup, csv_path)
        # sync rolled back csv to skill too
        try:
            skill = _skill_csv_path()
            if skill.parent.exists():
                shutil.copy2(csv_path, skill)
        except Exception:
            pass
        now = now_iso()
        con.execute(
            """UPDATE dict_csv_candidates
               SET status='pending', updated_at=?, reviewer=?, csv_backup_path=?, selftest_result=?, note=?
               WHERE candidate_id=?""",
            (now, reviewer, str(backup), _json(audit), reason, candidate_id),
        )

    if not selftest.get("ok"):
        _rollback(f"selftest 失败，已回滚：{selftest.get('output_tail','')[-400:]}")
        raise FeedbackError(
            "VALIDATION_ERROR",
            "selftest 未通过，已自动回滚 CSV 追加并将候选退回 pending",
            {"selftest": selftest, "backup": str(backup)},
        )

    # verify consumption
    consumed = _verify_consumed(project_root, category, ocr_raw, truth)
    audit["consumed_check"] = consumed
    if not consumed.get("ok"):
        _rollback(f"abbr_map 未消费该条目，已回滚：{consumed}")
        raise FeedbackError(
            "VALIDATION_ERROR",
            "追加后 abbr_map 未消费该条目（可能类别/键不匹配），已自动回滚",
            {"consumed_check": consumed, "backup": str(backup)},
        )

    # sync to skill copy
    skill_copy = _skill_csv_path()
    skill_sync = {"path": str(skill_copy), "synced": False}
    try:
        if skill_copy.parent.exists():
            shutil.copy2(csv_path, skill_copy)
            skill_sync["synced"] = True
        else:
            skill_sync["skipped"] = "skill data dir not found"
    except Exception as exc:
        # non-fatal? spec says "追加成功后把 production 版整文件复制过去" - treat as error but CSV already passed selftest.
        # Better report error but keep approved? Or rollback? Safer to rollback to keep consistency.
        _rollback(f"同步 skill 副本失败，已回滚：{exc}")
        raise FeedbackError("IO_ERROR", f"同步 skill 副本失败，已回滚：{exc}", {"skill_copy": str(skill_copy)})
    audit["skill_sync"] = skill_sync

    now = now_iso()
    con.execute(
        """UPDATE dict_csv_candidates
           SET status='approved', updated_at=?, reviewer=?, approved_at=?, csv_backup_path=?, selftest_result=?, note=?
           WHERE candidate_id=?""",
        (now, reviewer, now, str(backup), _json(audit), "approved", candidate_id),
    )
    row2 = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    return {"candidate": _candidate_row_to_dict(row2), "idempotent": False, "selftest": selftest, "consumed_check": consumed, "skill_sync": skill_sync, "backup": str(backup)}


def _manual_category_for(field: str | None) -> str:
    if field == "镜片种类":
        return LENS_MANUAL_CATEGORY
    if field == "UV":
        return UV_MANUAL_CATEGORY
    if field == "订单编号":
        return ORDER_SPECIAL_CATEGORY
    return OTHER_MANUAL_CATEGORY


def confirm_candidate(
    con: sqlite3.Connection,
    project_root: Path,
    candidate_id: str,
    *,
    truth: str | None = None,
    reviewer: str = "webui",
) -> dict:
    """人工核查结束：确认当前映射并入库，清掉待处理。

    - 空值等价（NA / - / null 等）：入 SPECIAL_NULL_CATEGORY，库内生效；
    - 生产闭集内的硬映射：走 approve_candidate（CSV + selftest + skill 同步）；
    - 闭集外但人工确认的值：入「<字段>·人工确认 / 实时新增」库内类别，立即供复核建议与下拉，
      不污染生产闭集；同 OCR 串旧已批准冲突按「最新确认」软删除。
    """
    row = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    if row is None:
        raise FeedbackError("CANDIDATE_NOT_FOUND", f"词典候选不存在：{candidate_id}", {"candidate_id": candidate_id})
    if row["status"] == "approved":
        return {"candidate": _candidate_row_to_dict(row), "idempotent": True, "message": "已入库"}
    if row["status"] not in ("pending", "ambiguous", "rejected"):
        raise FeedbackError("INVALID_STATE_TRANSITION", f"候选状态 {row['status']} 不可确认", {"candidate_id": candidate_id})

    new_truth = str(truth or row["truth"] or "").strip()
    if not new_truth:
        raise FeedbackError("VALIDATION_ERROR", "确认入库前必须填写正确值（truth）", {"candidate_id": candidate_id})
    raw = str(row["ocr_raw"] or "").strip()
    raw_norm = _norm_raw(raw)
    field = _canonical_field(row["field_name"])
    abbr = load_abbr_map(project_root)
    hard = _all_hard_categories(abbr)

    if new_truth in NULL_EQUIVALENTS or new_truth.upper() == "NA" or new_truth == SPECIAL_NULL_TRUTH:
        category = SPECIAL_NULL_CATEGORY
        new_truth = SPECIAL_NULL_TRUTH
    elif field == "加工要求":
        suggestion = suggest_category_and_check("加工要求", raw, new_truth, abbr)
        category = suggestion["category"] if suggestion["category"] in hard else RUNTIME_REQ_CATEGORY
    elif field:
        suggestion = suggest_category_and_check(field, raw, new_truth, abbr)
        category = suggestion["category"] if suggestion["category"] in hard else _manual_category_for(field)
    else:
        category = OTHER_MANUAL_CATEGORY

    # 人工已拍板「以最新确认为准」：同字段同 OCR 串的旧已批准不同值软删除，避免残留歧义
    now = now_iso()
    old = con.execute(
        """SELECT candidate_id, field_name, truth FROM dict_csv_candidates
           WHERE status='approved' AND ocr_raw_norm=? AND candidate_id<>?""",
        (raw_norm, candidate_id),
    ).fetchall()
    for r in old:
        if _canonical_field(r["field_name"]) != field:
            continue
        if str(r["truth"] or "").strip() == new_truth:
            continue
        con.execute(
            """UPDATE dict_csv_candidates
               SET status='rejected', updated_at=?, reviewer=?, rejected_at=?, reject_reason=?
               WHERE candidate_id=?""",
            (now, reviewer, now, f"人工确认新映射 {raw}->{new_truth}，旧值作废", r["candidate_id"]),
        )

    con.execute(
        """UPDATE dict_csv_candidates
           SET truth=?, suggested_category=?, status='pending', updated_at=?, note=?
           WHERE candidate_id=?""",
        (new_truth, category, now, "人工确认入库", candidate_id),
    )
    try:
        result = approve_candidate(con, project_root, candidate_id, reviewer=reviewer)
    except FeedbackError as err:
        if err.code not in ("RECORD_ALREADY_DECIDED", "RECORD_PAYLOAD_CONFLICT"):
            raise
        # 生产 CSV 有不可自动消解的同键冲突：退为库内人工确认类别，保证核查能结束
        fallback = _manual_category_for(field)
        con.execute(
            """UPDATE dict_csv_candidates
               SET suggested_category=?, status='pending', updated_at=?, note=?
               WHERE candidate_id=?""",
            (fallback, now_iso(), f"CSV 冲突退库内生效：{err.message}", candidate_id),
        )
        result = approve_candidate(con, project_root, candidate_id, reviewer=reviewer)
    result["manual_confirm"] = True
    result["category"] = category
    return result


def reject_candidate(con: sqlite3.Connection, candidate_id: str, reviewer: str = "webui", reason: str = "") -> dict:
    row = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    if row is None:
        raise FeedbackError("CANDIDATE_NOT_FOUND", f"词典候选不存在：{candidate_id}", {"candidate_id": candidate_id})
    if row["status"] == "rejected":
        return {"candidate": _candidate_row_to_dict(row), "idempotent": True}
    now = now_iso()
    con.execute(
        "UPDATE dict_csv_candidates SET status='rejected', updated_at=?, reviewer=?, rejected_at=?, reject_reason=? WHERE candidate_id=?",
        (now, reviewer, now, reason or "", candidate_id),
    )
    row2 = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    return {"candidate": _candidate_row_to_dict(row2), "idempotent": False}


def check_candidate(con: sqlite3.Connection, project_root: Path, candidate_id: str) -> dict:
    """Impact preview (no writes)."""
    row = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    if row is None:
        raise FeedbackError("CANDIDATE_NOT_FOUND", f"词典候选不存在：{candidate_id}", {"candidate_id": candidate_id})
    cand = _candidate_row_to_dict(row)
    abbr = load_abbr_map(project_root)
    cats = _category_sets(abbr)
    category = row["suggested_category"]
    ocr_raw = row["ocr_raw"]
    truth = row["truth"]
    ocr_raw_norm = row["ocr_raw_norm"]
    field = _canonical_field(row["field_name"])

    # 1) closed-set check
    in_closed_set = False
    if field == "加工要求":
        in_closed_set = _truth_is_closed_req(truth, abbr)
    elif field == "镜片种类":
        in_closed_set = _truth_is_closed_lens(truth, abbr)
    elif field == "UV":
        in_closed_set = _truth_is_closed_uv(truth, abbr)
    hard_allowed = in_closed_set and category in _all_hard_categories(abbr) and category != AMBIGUOUS_CATEGORY

    # 2) hit scope
    hit_rows = con.execute(
        """SELECT r.record_id,r.batch_id,r.field_name,r.raw_ocr,r.final_value,r.review_status,r.image_path,r.grid_row
           FROM review_records r
           WHERE lower(trim(r.raw_ocr)) = ?
           ORDER BY r.batch_id, r.image_path, r.grid_row LIMIT 50""",
        (ocr_raw_norm,),
    ).fetchall()
    hits = []
    for h in hit_rows:
        hits.append({"record_id": h["record_id"], "batch_id": h["batch_id"], "field_name": h["field_name"], "raw_ocr": h["raw_ocr"], "final_value": h["final_value"], "review_status": h["review_status"], "image_path": h["image_path"], "grid_row": h["grid_row"]})

    # 3) before/after normalization on hit raws
    before_after = []
    for h in hits[:10]:
        raw = h["raw_ocr"]
        before = _norm_with_abbr(abbr, field, raw)
        before_after.append({"raw_ocr": raw, "before": before, "after": before, "field_name": h["field_name"]})

    # simulate by loading a temp abbr with candidate appended
    after_map_error = None
    selftest_sim = {"ok": None, "skipped": True, "reason": "not run"}
    temp_dir = None
    try:
        import tempfile, shutil as _shutil
        temp_dir = Path(tempfile.mkdtemp(prefix="ocrhc_dictcheck_"))
        # copy scripts+data needed for abbr_map and selftest
        prod = Path(project_root) / "production" / "加硬表识别"
        sim_prod = temp_dir / "production" / "加硬表识别"
        (sim_prod / "scripts").mkdir(parents=True, exist_ok=True)
        (sim_prod / "data").mkdir(parents=True, exist_ok=True)
        # copy minimal files
        for name in ["abbr_map.py", "recognize.py", "day_rules.py", "selftest_newrules.py", "build_standalone.py"]:
            src = prod / "scripts" / name
            if src.exists():
                _shutil.copy2(src, sim_prod / "scripts" / name)
        for pth in (prod / "data").glob("*"):
            if pth.is_file():
                _shutil.copy2(pth, sim_prod / "data" / pth.name)
        # append candidate row to simulated CSV
        sim_csv = sim_prod / "data" / "领域映射表.csv"
        if sim_csv.exists():
            basis = _build_basis(cand.get("evidence") or {})
            _append_csv_row(sim_csv, category, ocr_raw, truth, (cand.get("evidence") or {}).get("image_path") or "", basis)
        # load temp abbr
        sim_abbr = load_abbr_map_from_path(sim_prod / "scripts" / "abbr_map.py")
        for item in before_after:
            item["after"] = _norm_with_abbr(sim_abbr, field, item["raw_ocr"])

        # selftest simulation on temp copy
        selftest_sim = _run_selftest_at_root(temp_dir)
    except Exception as exc:
        after_map_error = f"{type(exc).__name__}: {exc}"
        selftest_sim = {"ok": False, "skipped": False, "error": after_map_error}
    finally:
        try:
            if temp_dir and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:
            pass

    # determine if approve should be allowed
    can_approve_hard = hard_allowed and selftest_sim.get("ok") is True
    csv_path = Path(project_root) / PROD_CSV_REL
    csv_mtime = csv_path.stat().st_mtime if csv_path.exists() else None

    return {
        "candidate": cand,
        "closed_set": {"in_closed_set": in_closed_set, "field": field, "truth": truth, "hard_allowed": hard_allowed, "category": category},
        "hit_count": len(hit_rows),
        "hits": hits[:10],
        "before_after": before_after,
        "selftest_sim": selftest_sim,
        "after_map_error": after_map_error,
        "can_approve_hard": can_approve_hard,
        "csv_mtime": csv_mtime,
        "warnings": ([] if hard_allowed else ["truth 不在边界闭集或类别不安全，禁止硬映射批准"]) + ([] if selftest_sim.get("ok") else ["selftest 模拟未通过，批准禁用"]),
    }


def _norm_with_abbr(abbr, field: str | None, raw: str) -> dict:
    try:
        if field == "加工要求":
            v, ok = abbr.norm_requirement(raw)
            return {"value": v, "ok": ok}
        if field == "镜片种类":
            v, ok = abbr.norm_lens(raw)
            return {"value": v, "ok": ok}
        if field == "UV":
            # uv uses norm_lens? or UV_CANON direct; be simple
            canon = getattr(abbr, "UV_CANON", {})
            k = str(raw).strip().lower()
            v = canon.get(k)
            return {"value": v or raw, "ok": v is not None}
    except Exception as exc:
        return {"value": None, "ok": False, "error": str(exc)}
    return {"value": raw, "ok": False}


def load_abbr_map_from_path(path: Path):
    name = f"_ocrhc_abbr_map_{hashlib.md5(str(path).encode()).hexdigest()}"
    sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_selftest_at_root(sim_root: Path) -> dict:
    recognize = sim_root / "production" / "加硬表识别" / "scripts" / "recognize.py"
    if not recognize.is_file():
        return {"ok": False, "skipped": False, "error": f"missing {recognize}"}
    empty_pkgs = sim_root / "runs" / "empty_pkgs"
    empty_pkgs.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["DSH_OCR_PKGS"] = str(empty_pkgs)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-B", str(recognize), "--selftest"],
        cwd=str(sim_root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    return {"ok": proc.returncode == 0 and ("60/60" in out), "exit_code": proc.returncode, "output_tail": out[-2000:]}


def mark_ambiguous_to_pending_judgement(con: sqlite3.Connection, project_root: Path, candidate_id: str, reviewer: str = "webui") -> dict:
    """Ambiguous items may only be registered into 待人工判断·多值歧义 (no hard mapping) or rejected."""
    row = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    if row is None:
        raise FeedbackError("CANDIDATE_NOT_FOUND", f"词典候选不存在：{candidate_id}", {"candidate_id": candidate_id})
    if row["status"] != "ambiguous":
        raise FeedbackError("INVALID_STATE_TRANSITION", "只有 ambiguous 候选可登记到待人工判断", {"status": row["status"]})
    # Write to CSV as 待人工判断·多值歧义 (code does not consume it) - still requires manual click and selftest? spec says "只能登记到待人工判断或拒绝".
    # We'll treat as an approval-like action but target category is AMBIGUOUS_CATEGORY.
    csv_path = Path(project_root) / PROD_CSV_REL
    if _csv_has_mapping(csv_path, AMBIGUOUS_CATEGORY, row["ocr_raw"]):
        # mark approved-like? Keep ambiguous but note.
        now = now_iso()
        con.execute("UPDATE dict_csv_candidates SET note=?, updated_at=? WHERE candidate_id=?", ("已存在于待人工判断登记", now, candidate_id))
        row2 = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
        return {"candidate": _candidate_row_to_dict(row2), "idempotent": True, "message": "CSV 已存在待人工判断登记"}
    evidence = _parse_json(row["evidence_json"], {})
    source = evidence.get("image_path") or ""
    basis = _build_basis(evidence) + "；同OCR串存在多值歧义，禁止硬映射"
    backup = _backup_file(csv_path)
    try:
        _append_csv_row(csv_path, AMBIGUOUS_CATEGORY, row["ocr_raw"], row["truth"], source, basis)
    except Exception as exc:
        shutil.copy2(backup, csv_path)
        raise FeedbackError("IO_ERROR", f"写入 CSV 失败：{exc}", {"path": str(csv_path)}) from exc
    selftest = _run_selftest(project_root)
    audit = {"selftest": selftest, "backup": str(backup), "csv": str(csv_path), "at": now_iso(), "category": AMBIGUOUS_CATEGORY}
    if not selftest.get("ok"):
        shutil.copy2(backup, csv_path)
        try:
            skill = _skill_csv_path()
            if skill.parent.exists():
                shutil.copy2(csv_path, skill)
        except Exception:
            pass
        con.execute("UPDATE dict_csv_candidates SET updated_at=?, selftest_result=?, csv_backup_path=?, note=? WHERE candidate_id=?",
                    (now_iso(), _json(audit), str(backup), "登记待人工判断时 selftest 失败，已回滚", candidate_id))
        raise FeedbackError("VALIDATION_ERROR", "selftest 未通过，已回滚", {"selftest": selftest})
    # sync skill
    skill_copy = _skill_csv_path()
    if skill_copy.parent.exists():
        shutil.copy2(csv_path, skill_copy)
    audit["skill_sync"] = {"path": str(skill_copy), "synced": skill_copy.parent.exists()}
    now = now_iso()
    con.execute(
        """UPDATE dict_csv_candidates SET status='approved', suggested_category=?, updated_at=?, reviewer=?, approved_at=?, csv_backup_path=?, selftest_result=?, note=?
           WHERE candidate_id=?""",
        (AMBIGUOUS_CATEGORY, now, reviewer, now, str(backup), _json(audit), "登记到待人工判断·多值歧义（不硬映射）", candidate_id),
    )
    row2 = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    return {"candidate": _candidate_row_to_dict(row2), "idempotent": False, "selftest": selftest, "backup": str(backup)}


# ---------------------------------------------------------------------------
# 手动添加 / 删除映射 + 相似映射建议（工人简写 → 边界字典模糊匹配）
# ---------------------------------------------------------------------------
def add_dict_candidate(
    con: sqlite3.Connection,
    project_root: Path,
    ocr_raw: str,
    truth: str,
    field_name: str,
    *,
    note: str = "",
    reviewer: str = "webui",
    diameter_flag: bool = False,
    allow_new_value: bool = False,
) -> dict:
    """手动添加映射候选。纪律：只建 pending 候选，绝不自动批准——批准仍走 approve_candidate。
    特殊类别（订单编号特殊词/空值等价）为非硬映射：批准不写 CSV、不跑 selftest。
    镜片种类可选 diameter_flag（含直径标注）：镀膜表工作流依赖直径——不写默认、写了按写的来；加硬表不需要。"""
    raw = str(ocr_raw or "").strip()
    truth = str(truth or "").strip()
    if not raw or not truth:
        raise FeedbackError("VALIDATION_ERROR", "OCR串 和 规范值 都必须非空", {})
    extra: dict = {}
    abbr = load_abbr_map(project_root)
    field = _canonical_field(field_name)
    if str(field_name or "").strip() in ("特殊", "特殊（空值等价）"):
        # 空值等价：truth 固定为「空」；raw 为 "-" / "--" / "null" 等表示空的写法
        category = SPECIAL_NULL_CATEGORY
        reason = "空值等价（与 null/空 一样处理）"
        truth = SPECIAL_NULL_TRUTH
    elif field == "订单编号":
        suggestion = suggest_category_and_check("订单编号", raw, truth, abbr)
        category = suggestion["category"]
        reason = suggestion["reason"] or ("模式规则" if "*" in raw else "特殊词映射")
    elif field == "加工要求" and allow_new_value and not _truth_is_closed_req(truth, abbr):
        # 实时加字典：闭集里没有的新加工要求值，直接入库供复核建议/下拉，不动生产闭集
        category = RUNTIME_REQ_CATEGORY
        reason = "实时新增加工要求值（非硬映射，立即供复核建议）"
    elif field:
        suggestion = suggest_category_and_check(field, raw, truth, abbr)
        category = suggestion["category"]
        reason = suggestion["reason"]
    else:
        category = AMBIGUOUS_CATEGORY
        reason = f"字段不在词典字段集（{field_name!r}），只登记到待人工判断"
    if field == "镜片种类" and diameter_flag:
        extra["diameter_flag"] = True
    raw_norm = _norm_raw(raw)
    rows, conflicts = _find_conflict(con, category, raw_norm, truth)
    approved_conflicts = [r for r in conflicts if r["status"] == "approved"]
    if approved_conflicts:
        raise FeedbackError(
            "RECORD_PAYLOAD_CONFLICT",
            "已存在同 OCR 串不同规范值的已批准映射（多值歧义，禁止硬映射）",
            {"conflicts": [{"candidate_id": r["candidate_id"], "truth": r["truth"]} for r in approved_conflicts]},
        )
    same = next((r for r in rows if r["status"] in ("pending", "approved") and str(r["truth"]) == truth), None)
    if same is not None:
        return {"candidate": get_dict_candidate(con, same["candidate_id"]), "idempotent": True, "message": "相同映射已存在"}
    now = now_iso()
    cid = _new_id("dc", "manual", category, raw_norm, truth, now, reviewer)
    evidence = {
        "image_path": "",
        "grid_row": None,
        "grid_col": None,
        "record_id": "manual",
        "batch_id": "manual",
        "raw_ocr": raw,
        "truth": truth,
        "decision_action": "manual_add",
        "decision_source": "webui手动添加",
        "suggestion_reason": reason,
        **extra,
    }
    con.execute(
        """INSERT OR IGNORE INTO dict_csv_candidates(
             candidate_id, record_id, batch_id, field_name, ocr_raw, ocr_raw_norm, truth,
             suggested_category, status, evidence_json, decision_source, created_at, updated_at, reviewer, note)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (cid, "manual", "manual", str(field_name or ""), raw, raw_norm, truth, category,
         "pending", _json(evidence), "manual_add", now, now, reviewer, note or ""),
    )
    result = {
        "candidate": get_dict_candidate(con, cid),
        "idempotent": False,
        "category": category,
        "ambiguous": category == AMBIGUOUS_CATEGORY,
        "non_hard": category in NON_HARD_CATEGORIES and category != AMBIGUOUS_CATEGORY,
        "reason": reason,
    }
    # 添加即入库：非歧义候选直接批准进字典（硬映射走 selftest 闸门，失败留 pending 待改）
    if category != AMBIGUOUS_CATEGORY:
        try:
            ap = approve_candidate(con, project_root, cid, reviewer=reviewer)
            ap["added_id"] = cid
            ap["category"] = category
            return ap
        except FeedbackError as err:
            con.execute(
                "UPDATE dict_csv_candidates SET note=? WHERE candidate_id=?",
                (f"入库未成功：{err.message}", cid),
            )
            result["approved"] = False
            result["reason"] = err.message
            result["candidate"] = get_dict_candidate(con, cid)
            return result
    return result


def delete_dict_candidate(
    con: sqlite3.Connection,
    project_root: Path,
    candidate_id: str,
    *,
    reviewer: str = "webui",
    reason: str = "",
) -> dict:
    """删除映射。approved：从生产 CSV 移除该行 + 同步 skill 副本 + selftest 失败自动回滚；
    其余状态：标记 rejected（软删除，保留审计痕迹）。"""
    row = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    if row is None:
        raise FeedbackError("CANDIDATE_NOT_FOUND", f"词典候选不存在：{candidate_id}", {"candidate_id": candidate_id})
    if row["status"] != "approved":
        res = reject_candidate(con, candidate_id, reviewer=reviewer, reason=f"deleted: {reason}")
        res["removed_from_csv"] = False
        return res

    category = row["suggested_category"]
    ocr_raw = row["ocr_raw"]
    raw_norm = _norm_raw(ocr_raw)
    csv_path = Path(project_root) / PROD_CSV_REL
    if not csv_path.is_file():
        raise FeedbackError("IO_ERROR", f"生产 CSV 不存在：{csv_path}", {"path": str(csv_path)})
    backup = _backup_file(csv_path)
    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            fieldnames = reader.fieldnames or ["类别", "OCR串", "规范值", "来源", "依据"]
            kept = [
                r for r in reader
                if not (str(r.get("类别") or "").strip() == category and _norm_raw(r.get("OCR串") or "") == raw_norm)
            ]
        with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fieldnames)
            w.writeheader()
            w.writerows(kept)
    except Exception as exc:  # noqa: BLE001
        shutil.copy2(backup, csv_path)
        raise FeedbackError("IO_ERROR", f"重写 CSV 失败，已回滚：{exc}", {"path": str(csv_path)}) from exc

    selftest = _run_selftest(project_root)
    if not selftest.get("ok"):
        shutil.copy2(backup, csv_path)
        raise FeedbackError(
            "VALIDATION_ERROR",
            "删除后 selftest 未通过，已回滚 CSV",
            {"selftest": selftest, "backup": str(backup)},
        )
    skill_copy = _skill_csv_path()
    skill_sync = {"path": str(skill_copy), "synced": False}
    try:
        if skill_copy.parent.exists():
            shutil.copy2(csv_path, skill_copy)
            skill_sync["synced"] = True
    except Exception as exc:  # noqa: BLE001
        shutil.copy2(backup, csv_path)
        raise FeedbackError("IO_ERROR", f"同步 skill 副本失败，已回滚：{exc}", {"skill_copy": str(skill_copy)}) from exc

    now = now_iso()
    con.execute(
        "UPDATE dict_csv_candidates SET status='rejected', updated_at=?, reviewer=?, rejected_at=?, reject_reason=?, csv_backup_path=?, selftest_result=? WHERE candidate_id=?",
        (now, reviewer, now, f"deleted: {reason}", str(backup), _json({"selftest": selftest, "backup": str(backup), "skill_sync": skill_sync, "at": now}), candidate_id),
    )
    row2 = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    return {
        "candidate": _candidate_row_to_dict(row2),
        "idempotent": False,
        "removed_from_csv": True,
        "selftest": selftest,
        "skill_sync": skill_sync,
        "backup": str(backup),
    }


# 空格等价写法：不写 / '-' / 斜线划掉 / null / NA（用户 2026-12-23 明确）
NULL_EQUIVALENTS = {"-", "--", "---", "null", "na", "none", "空", "—", "－", "/", "//", "\\", "／", "＼"}
_NUMERIC_RAW_RE = _re.compile(r"^-?\d+(?:\.\d+)?$")


def _lens_features(text: str) -> dict:
    """镜片种类结构化要素：屈光度 / 材质MR号 / 球面形态 / UV++。

    球面形态分三类（2026-12-28 业务规则）：「球面基片」写作 球；「球面模块」写作 球模；
    「非球面」写作 非/珠。1.60球 与 1.60球模 是两种不同镜片，不能互相当作近似命中。
    """
    s = str(text or "").lower().replace(" ", "")
    ref = ""
    m = _re.search(r"1[.,]?(\d{2,3})", s)
    if m:
        d = m.group(1)
        ref = "1." + (d[:3] if d[:2] in ("49", "50") else d[:2])
    mat = ""
    m = _re.search(r"mr\s*-?\s*(10|[789])", s)
    if m:
        mat = m.group(1)
    else:
        m = _re.search(r"-(10|[789])(?![0-9])", s)
        if m:
            mat = m.group(1)
    if "非" in s:
        sph = "非"
    elif "球" in s and "模" in s:
        sph = "球模"
    elif "球" in s:
        sph = "球"
    else:
        sph = ""
    if "uv++" in s or "uv＋＋" in s:
        uv = "uv++"
    elif "uv" in s:
        uv = "uv"
    elif "plus" in s:
        uv = "plus"
    else:
        uv = ""
    return {"ref": ref, "mat": mat, "sph": sph, "uv": uv}


def _lens_similarity(raw_norm: str, target_raw: str, target_truth: str) -> float:
    """镜片种类要素打分，避免 1.602 与 1.672 只差一位就互相误命中。"""
    import difflib

    a = _lens_features(raw_norm)
    b = _lens_features(target_raw + " " + target_truth)
    score = 0.0
    if a["ref"] and b["ref"]:
        score += 0.35 if a["ref"] == b["ref"] else -0.35
    if a["mat"] and b["mat"]:
        score += 0.25 if a["mat"] == b["mat"] else -0.20
    if a["sph"] and b["sph"]:
        score += 0.20 if a["sph"] == b["sph"] else -0.15
    if a["uv"] or b["uv"]:
        score += 0.15 if a["uv"] == b["uv"] else -0.05
    score += 0.20 * difflib.SequenceMatcher(None, raw_norm, target_raw).ratio()
    return score


def suggest_from_dict(con: sqlite3.Connection, raw: str, field_name: str | None = None, limit: int = 5) -> list[dict]:
    """边界字典建议：工人简写 raw → 已批准映射里找最像的 truth。纯只读。

    字段级策略（实测 251 格后收紧）：
    - 特殊字典·空值等价：跨字段生效，但只认 '-' / '--' / null / NA / 空 等精确空值写法；
    - 其余类别：必须字段完全一致，绝不跨字段套用（避免「伤 一」命中「订单编号 一 → 车房」）；
    - 纯数字 raw：数字不需要字典，直接跳过；
    - 订单特殊词/镜片简写：精确命中或 '*' 模式 fullmatch 才 auto_fill；
      模糊匹配只作为参考建议（score >= 0.65 且 raw 足够长），不自动填入复核框。
    """
    import difflib

    raw_norm = _norm_raw(raw)
    if not raw_norm:
        return []
    field = _canonical_field(field_name) if field_name else None
    is_null_raw = raw_norm in NULL_EQUIVALENTS
    if not is_null_raw and _NUMERIC_RAW_RE.fullmatch(raw_norm):
        return []
    if field == "加工要求" and not is_null_raw and is_ambiguous_requirement_ocr(raw):
        return []  # 含数字的加工要求 OCR 串是多值歧义字形，不做任何映射建议
    rows = con.execute(
        "SELECT candidate_id, field_name, ocr_raw, ocr_raw_norm, truth, suggested_category, evidence_json FROM dict_csv_candidates WHERE status='approved'"
    ).fetchall()
    scored = []
    for r in rows:
        cat = r["suggested_category"] or ""
        t = r["ocr_raw_norm"]
        is_special_null = cat == SPECIAL_NULL_CATEGORY
        is_pattern = "*" in t
        if is_special_null:
            if not is_null_raw or t not in NULL_EQUIVALENTS:
                continue
            ratio = 0.99
            exact = True
        else:
            if field is None or (_canonical_field(r["field_name"]) or r["field_name"]) != field:
                continue
            if is_null_raw:
                continue
            if field == "加工要求" and is_ambiguous_requirement_ocr(r["ocr_raw_norm"]):
                continue
            if t == raw_norm:
                ratio = 0.99
                exact = True
            elif is_pattern:
                pattern = _re.escape(t).replace(r"\*", ".*")
                if not _re.fullmatch(pattern, raw_norm):
                    continue
                ratio = 0.95
                exact = True  # 模式规则是用户定义的确定性规则，可直接套用
            else:
                # 短串模糊匹配误命中率高，只做精确匹配
                if len(raw_norm) < 3 or len(t) < 3:
                    continue
                if field == "镜片种类":
                    ratio = _lens_similarity(raw_norm, t, str(r["truth"] or ""))
                else:
                    ratio = difflib.SequenceMatcher(None, raw_norm, t).ratio()
                    head = min(len(raw_norm), len(t), 4)
                    if head >= 2 and (t.startswith(raw_norm[:head]) or raw_norm.startswith(t[:head])):
                        ratio += 0.08  # 简写一般是开头一致缩尾
                if ratio < 0.65:
                    continue
                exact = False
        scored.append((min(ratio, 0.99), exact, r))
    scored.sort(key=lambda x: (-x[0], not x[1]))
    out = []
    for score, exact, r in scored[: int(limit)]:
        ev = _parse_json(r["evidence_json"], {})
        out.append({
            "candidate_id": r["candidate_id"],
            "field_name": r["field_name"],
            "ocr_raw": r["ocr_raw"],
            "truth": r["truth"],
            "score": round(score, 2),
            "suggested_category": r["suggested_category"],
            "diameter_flag": bool(ev.get("diameter_flag")),
            "special": r["suggested_category"] == SPECIAL_NULL_CATEGORY,
            "pattern": "*" in r["ocr_raw_norm"],
            "exact": exact,
            "auto_fill": exact,
        })
    return out


def suggest_from_dict_batch(con: sqlite3.Connection, items: list[dict], limit: int = 1) -> dict:
    """批量模糊匹配：[{record_id, raw, field}] → {record_id: best|None}。映射值列整列填充用。"""
    out: dict[str, dict | None] = {}
    for it in items[:500]:
        if not isinstance(it, dict):
            continue
        rid = it.get("record_id")
        raw = it.get("raw")
        if not rid or not raw:
            continue
        matches = suggest_from_dict(con, str(raw), it.get("field"), limit=limit)
        out[str(rid)] = matches[0] if matches else None
    return out


def dict_truth_values(con: sqlite3.Connection) -> dict:
    """按规范字段分组返回已批准 truth 集合（复核框下拉 datalist 用）。"""
    rows = con.execute(
        "SELECT field_name, truth FROM dict_csv_candidates WHERE status='approved' ORDER BY updated_at DESC"
    ).fetchall()
    grouped: dict[str, list] = {}
    for r in rows:
        field = _canonical_field(r["field_name"]) or r["field_name"]
        t = str(r["truth"] or "").strip()
        if not t:
            continue
        bucket = grouped.setdefault(field, [])
        if field == "加工要求" and not is_valid_requirement_value(t):
            continue
        if t not in bucket:
            bucket.append(t)
    return grouped


def edit_candidate(
    con: sqlite3.Connection,
    project_root: Path,
    candidate_id: str,
    *,
    ocr_raw: str | None = None,
    truth: str | None = None,
    reviewer: str = "webui",
) -> dict:
    """修改映射（不对就改成正确值）：重算类别/歧义 → 无冲突则直接批准入库；
    歧义或 selftest 失败则留在 pending（reason 说明）。"""
    row = con.execute("SELECT * FROM dict_csv_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    if row is None:
        raise FeedbackError("CANDIDATE_NOT_FOUND", f"词典候选不存在：{candidate_id}", {"candidate_id": candidate_id})
    raw = str(ocr_raw if ocr_raw is not None else row["ocr_raw"] or "").strip()
    truth = str(truth if truth is not None else row["truth"] or "").strip()
    if not raw or not truth:
        raise FeedbackError("VALIDATION_ERROR", "OCR串 和 正确值 都必须非空", {})
    field_name = row["field_name"]
    if str(field_name).strip() in ("特殊", "特殊（空值等价）"):
        category = SPECIAL_NULL_CATEGORY
        truth = SPECIAL_NULL_TRUTH
        ambiguous = False
        reason = "空值等价（与 null/空 一样处理）"
    else:
        abbr = load_abbr_map(project_root)
        field = _canonical_field(field_name)
        if field:
            s = suggest_category_and_check(field, raw, truth, abbr)
            category = s["category"]
            ambiguous = bool(s["ambiguous"])
            reason = s["reason"]
        else:
            category = OTHER_MANUAL_CATEGORY
            ambiguous = False
            reason = f"库内人工确认（字段不在闭集：{field_name!r}）"
        if ambiguous:
            # 人工已改成正确值：闭集外也直接入库生效，不留待处理
            category = _manual_category_for(field)
            reason = (reason + "（库内人工确认）").strip()
            ambiguous = False
    raw_norm = _norm_raw(raw)
    _rows, conflicts = _find_conflict(con, category, raw_norm, truth, exclude_id=candidate_id)
    approved_conflicts = [r for r in conflicts if r["status"] == "approved"]
    if approved_conflicts:
        raise FeedbackError(
            "RECORD_PAYLOAD_CONFLICT",
            "已存在同 OCR 串不同正确值的已批准映射（多值歧义）",
            {"conflicts": [{"candidate_id": r["candidate_id"], "truth": r["truth"]} for r in approved_conflicts]},
        )
    now = now_iso()
    ev = _parse_json(row["evidence_json"], {})
    ev["raw_ocr"] = raw
    ev["truth"] = truth
    ev["suggestion_reason"] = reason
    con.execute(
        """UPDATE dict_csv_candidates
           SET ocr_raw=?, ocr_raw_norm=?, truth=?, suggested_category=?, status='pending',
               evidence_json=?, updated_at=?, reviewer=?, note=?
           WHERE candidate_id=?""",
        (raw, raw_norm, truth, category, _json(ev), now, reviewer, f"人工修改：{reason}" if reason else "人工修改", candidate_id),
    )
    if ambiguous or category == AMBIGUOUS_CATEGORY:
        return {
            "candidate": get_dict_candidate(con, candidate_id),
            "approved": False,
            "reason": reason or "同简写多个正确值 / truth 不在闭集，留待确认",
        }
    try:
        res = approve_candidate(con, project_root, candidate_id, reviewer=reviewer)
        res["approved"] = True
        return res
    except FeedbackError as err:
        con.execute(
            "UPDATE dict_csv_candidates SET note=? WHERE candidate_id=?",
            (f"入库未成功：{err.message}", candidate_id),
        )
        return {"candidate": get_dict_candidate(con, candidate_id), "approved": False, "reason": err.message}
