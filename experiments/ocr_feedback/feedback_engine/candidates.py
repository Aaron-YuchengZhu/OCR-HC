"""Deterministic candidate generation (T3).

Reads the approved correction facts already stored by the T2 engine and writes
pending dictionary / rule candidates.  It never calls OCR, never writes
production files, and never reads candidates back into recognition.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .db import now_iso, transaction
from .errors import FeedbackError
from .ingest import canonical_json, sha256_text
from .review import _require_batch

TZ = timezone(timedelta(hours=8))

FIELD_TO_DICTIONARY = {
    "订单编号": "order",
    "镜片种类": "lens",
    "加工要求": "process",
}

KEY_FIELDS = {
    "order": ("prefix", "customer", "valid_from", "valid_to", "origin"),
    "lens": ("refractive_index", "material", "base_curve", "lens_type", "diameter", "parse_status"),
    "process": ("membrane_system", "raw_abbr", "normalized_abbr"),
}

PROCESS_FAMILY_RULES = (
    (("防雾", "PEM"), "防雾膜"),
    (("防滑", "PSH"), "防滑膜"),
    (("蓝", "BLUE"), "蓝膜"),
)

QUANTITY_FIELDS = {"新片投产", "加硬报废", "新片投产数", "加硬报废数"}

RESEARCH_NOTE = "【研究性候选：需业务给出 test_cases/证据后才能批准】"


def _load_json(text, default):
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _family(value: str | None) -> str:
    text = (value or "").upper()
    if text == "SH":
        return "防滑膜"
    for needles, family in PROCESS_FAMILY_RULES:
        if any(n.upper() in text for n in needles):
            return family
    return "unknown"


def _abbr_map(root: Path):
    scripts = root / "production" / "加硬表识别" / "scripts"
    if not scripts.is_dir():
        raise FeedbackError("IO_ERROR", "缺少生产 abbr_map 脚本目录", {"path": str(scripts)})
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    sys.dont_write_bytecode = True
    try:
        import abbr_map  # type: ignore
    except Exception as exc:  # pragma: no cover - depends on production files
        raise FeedbackError(
            "IO_ERROR",
            "无法加载生产 abbr_map（缺少 data/加工名称缩写.csv 或 领域映射表.csv）",
            {"error": str(exc)},
        ) from exc
    return abbr_map


def _strip(value) -> str:
    return (value or "").strip()


def _lens_context(target: str, abbr) -> dict:
    refr_match = re.search(r"1[.,]\d{2,3}", target)
    refr = None
    if refr_match:
        refr = refr_match.group(0).replace(",", ".")
    material = None
    candidates = sorted(set(abbr.MATERIAL) | set(abbr.MODEL), key=lambda s: (-len(s), s))
    for name in candidates:
        if name in target:
            material = name
            break
    lens_type = None
    if "球模" in target and "非" not in target:
        lens_type = "球面模块"  # 2026-12-28：球=球面基片，球模=球面模块，两类不同
    else:
        for face in ("非球面", "球面", "非", "珠", "球"):
            if face in target:
                lens_type = abbr.FACE.get(face)
                break
    diameter = None
    for d in ("65", "70", "75"):
        if target.endswith(d):
            diameter = d
            break
    base_curve = None
    for match in re.finditer(r"\d+\.\d{2,3}", target):
        if refr_match and match.span() == refr_match.span():
            continue
        base_curve = match.group(0)
        break
    parse_status = "ok" if refr and material else "needs_review"
    return {
        "refractive_index": refr,
        "material": material,
        "base_curve": base_curve,
        "lens_type": lens_type,
        "diameter": diameter,
        "parse_status": parse_status,
    }


def _order_prefix_table(root: Path) -> list[tuple[str, str | None]]:
    path = root / "data" / "catalog" / "素材库_精简.json"
    try:
        text = path.read_text(encoding="utf-8-sig")
        data = json.loads(text)
    except (OSError, ValueError) as exc:
        raise FeedbackError("IO_ERROR", f"无法读取订单前缀目录：{path}", {"error": str(exc)}) from exc
    rows = data.get("订单前缀映射")
    if not isinstance(rows, list):
        raise FeedbackError("IO_ERROR", f"订单前缀目录格式不正确：{path}", {"path": str(path)})
    grouped: dict[str, set[str]] = {}
    for row in rows:
        prefix = _strip(str(row.get("前缀", ""))).upper()
        customer = _strip(str(row.get("客户简称", ""))) or None
        if not prefix:
            continue
        grouped.setdefault(prefix, set()).add(customer)
    table = []
    for prefix in sorted(grouped, key=lambda p: (-len(p), p)):
        customers = {c for c in grouped[prefix] if c}
        table.append((prefix, next(iter(customers)) if len(customers) == 1 else None))
    return table


def _order_context(target: str, table: list[tuple[str, str | None]], abbr) -> dict:
    if abbr.norm_order(target) != target:
        raise FeedbackError("ORDER_PLACEHOLDER", "订单号是占位值，不作词典证据", {"target_value": target})
    upper = target.upper()
    for prefix, customer in table:
        if upper.startswith(prefix):
            return {
                "prefix": prefix,
                "customer": customer,
                "valid_from": None,
                "valid_to": None,
                "origin": "review_lens_process",
                "prefix_source": "catalog_ambiguous" if customer is None else "catalog",
            }
    leading = re.match(r"[A-Za-z]+", target)
    return {
        "prefix": leading.group(0).upper() if leading else "",
        "customer": None,
        "valid_from": None,
        "valid_to": None,
        "origin": "review_lens_process",
        "prefix_source": "leading_alpha",
    }


def _process_context(target: str) -> dict:
    family = _family(target)
    return {
        "membrane_system": family,
        "raw_abbr": None,
        "normalized_abbr": target,
        "raw_membrane_system": None,
        "process_requirement": target,
    }


def _dictionary_key(dictionary_type: str, source: str, target: str, context: dict) -> tuple[str, str]:
    key_fields = {k: context.get(k) for k in KEY_FIELDS[dictionary_type]}
    context_key = canonical_json(key_fields)
    dedupe = sha256_text(f"{dictionary_type}\n{source}\n{target}\n{context_key}")
    return dedupe, context_key


def _quantity_pattern(raw: str) -> list[str]:
    if not re.fullmatch(r"[1-9]\d{2,}", raw):
        return []
    out = []
    for i in range(1, len(raw) - 1):
        if raw[i] != "0":
            continue
        cand = raw[:i] + "." + raw[i + 1 :]
        if not cand.endswith(".5"):
            continue
        try:
            if not (Decimal(cand) < Decimal(raw)):
                continue
        except InvalidOperation:
            continue
        out.append(cand)
    return sorted(set(out))


def _dictionary_evidence(row, correction) -> dict:
    return {
        "record_id": row["record_id"],
        "correction_id": correction["correction_id"],
        "batch_id": row["batch_id"],
        "at": correction["timestamp"],
        "reviewer": correction["reviewer"],
    }


def _merge_unique(items: list, new_items: list, key_fn) -> bool:
    seen = {key_fn(i) for i in items}
    changed = False
    for item in new_items:
        k = key_fn(item)
        if k not in seen:
            items.append(item)
            seen.add(k)
            changed = True
    return changed


def _upsert_dictionary(con, candidate: dict, stats: dict, skipped: list) -> str:
    existing = con.execute(
        "SELECT * FROM dictionary_candidates WHERE dedupe_key = ?", (candidate["dedupe_key"],)
    ).fetchone()
    if existing is None:
        con.execute(
            """INSERT INTO dictionary_candidates
               (candidate_id, dictionary_type, source_value, target_value, context, context_key,
                dedupe_key, evidence_count, evidence_records, counter_examples, status, created_at, note)
               VALUES (?,?,?,?,?,?,?,?,?,?, 'pending', ?, ?)""",
            (
                candidate["candidate_id"],
                candidate["dictionary_type"],
                candidate["source_value"],
                candidate["target_value"],
                canonical_json(candidate["context"]),
                candidate["context_key"],
                candidate["dedupe_key"],
                len(candidate["evidence_records"]),
                canonical_json(candidate["evidence_records"]),
                canonical_json(candidate["counter_examples"]),
                candidate["created_at"],
                candidate.get("note"),
            ),
        )
        stats["created"] += 1
        return candidate["candidate_id"]
    if existing["status"] != "pending":
        skipped.append(
            {
                "record_id": candidate["evidence_records"][0]["record_id"] if candidate["evidence_records"] else None,
                "reason": "CANDIDATE_TERMINAL",
                "detail": {"candidate_id": existing["candidate_id"], "status": existing["status"]},
            }
        )
        return existing["candidate_id"]

    evidence = _load_json(existing["evidence_records"], [])
    context = _load_json(existing["context"], {})
    changed = _merge_unique(evidence, candidate["evidence_records"], lambda i: i.get("record_id"))
    batch_ids = sorted(set(context.get("batch_ids", [])) | set(candidate["context"].get("batch_ids", [])))
    if batch_ids != context.get("batch_ids", []):
        context["batch_ids"] = batch_ids
        changed = True
    counters = _load_json(existing["counter_examples"], [])
    changed = _merge_unique(counters, candidate["counter_examples"], lambda i: canonical_json(i)) or changed
    if changed:
        con.execute(
            """UPDATE dictionary_candidates
               SET evidence_count=?, evidence_records=?, counter_examples=?, context=?
               WHERE candidate_id=? AND status='pending'""",
            (len(evidence), canonical_json(evidence), canonical_json(counters), canonical_json(context), existing["candidate_id"]),
        )
        stats["updated"] += 1
    else:
        stats["unchanged"] += 1
    return existing["candidate_id"]


def _upsert_rule(con, candidate: dict, stats: dict) -> str:
    existing = con.execute("SELECT * FROM rule_candidates WHERE dedupe_key = ?", (candidate["dedupe_key"],)).fetchone()
    if existing is None:
        con.execute(
            """INSERT INTO rule_candidates
               (rule_id, rule_type, description, applicable_fields, trigger_conditions,
                candidate_generation_logic, evidence, counter_examples, test_cases,
                dedupe_key, status, created_at, note)
               VALUES (?,?,?,?,?,?,?,?,?,?, 'pending', ?, ?)""",
            (
                candidate["rule_id"],
                candidate["rule_type"],
                candidate["description"],
                canonical_json(candidate["applicable_fields"]),
                canonical_json(candidate["trigger_conditions"]),
                candidate["candidate_generation_logic"],
                canonical_json(candidate["evidence"]),
                canonical_json(candidate["counter_examples"]),
                canonical_json(candidate["test_cases"]),
                candidate["dedupe_key"],
                candidate["created_at"],
                candidate.get("note"),
            ),
        )
        stats["created"] += 1
        return candidate["rule_id"]
    if existing["status"] != "pending":
        return existing["rule_id"]
    evidence = _load_json(existing["evidence"], [])
    tests = _load_json(existing["test_cases"], [])
    counters = _load_json(existing["counter_examples"], [])
    changed = _merge_unique(evidence, candidate["evidence"], lambda i: i.get("record_id"))
    changed = _merge_unique(tests, candidate["test_cases"], lambda i: canonical_json(i)) or changed
    changed = _merge_unique(counters, candidate["counter_examples"], lambda i: canonical_json(i)) or changed
    if changed:
        con.execute(
            """UPDATE rule_candidates SET evidence=?, test_cases=?, counter_examples=?
               WHERE rule_id=? AND status='pending'""",
            (canonical_json(evidence), canonical_json(tests), canonical_json(counters), existing["rule_id"]),
        )
        stats["updated"] += 1
    else:
        stats["unchanged"] += 1
    return existing["rule_id"]


def _make_rule(rule_type: str, description: str, fields: list[str], conditions: list[str], logic: str,
               evidence: list, counters: list, tests: list, research: bool) -> dict:
    if research:
        logic = logic + "\n" + RESEARCH_NOTE
    payload = {"fields": sorted(fields), "conditions": conditions, "logic": logic}
    dedupe = sha256_text(rule_type + "\n" + canonical_json(payload))
    return {
        "rule_id": "rc_" + dedupe[:16],
        "rule_type": rule_type,
        "description": description,
        "applicable_fields": sorted(fields),
        "trigger_conditions": conditions,
        "candidate_generation_logic": logic,
        "evidence": evidence,
        "counter_examples": counters,
        "test_cases": tests,
        "dedupe_key": dedupe,
        "created_at": None,
    }


QUANTITY_COUNTERS = [
    {"value": "100", "note": "合法整数含 0，禁止全量替换"},
    {"value": "2005", "note": "合法整数含 0，禁止全量替换"},
]


def _since_bound(raw: str | None) -> str | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        raise FeedbackError("VALIDATION_ERROR", "--since 不能为空", {"path": "since"})
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise FeedbackError("VALIDATION_ERROR", "--since 不是合法 ISO-8601 时间", {"path": "since", "got": raw}) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.isoformat(timespec="seconds")


def derive_candidates(con, root: Path, batch: str | None = None, since: str | None = None,
                      dry_run: bool = False) -> dict:
    """Generate pending candidates. Returns the T3 result dict."""
    bound = _since_bound(since)
    if batch is not None:
        _require_batch(con, batch)
    where = []
    params: list = []
    if batch is not None:
        where.append("r.batch_id = ?")
        params.append(batch)
    if bound is not None:
        where.append("r.reviewed_at >= ?")
        params.append(bound)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    rows = con.execute(
        f"SELECT r.* FROM review_records r {clause} ORDER BY r.batch_id, r.grid_row, r.grid_col, r.field_name, r.record_id",
        params,
    ).fetchall()

    corrected = [r for r in rows if r["review_status"] == "corrected"
                 and r["correction_type"] in ("adopt_candidate", "manual_input")
                 and r["human_corrected_value"] is not None
                 and _strip(r["raw_ocr"]) != _strip(r["human_corrected_value"])]
    flagged = [r for r in rows if _load_json(r["business_rule_flags"], [])]

    result = {
        "batch": batch,
        "since": since,
        "dry_run": dry_run,
        "scanned": {"records": len(rows), "corrected": len(corrected), "flagged": len(flagged)},
        "dictionary": {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0},
        "rule": {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0},
        "candidates": {"dictionary": [], "rule": []},
        "skipped": [],
        "warnings": [],
    }
    abbr = None
    order_table = None
    created_at = now_iso()

    class _Rollback(Exception):
        pass

    try:
        with transaction(con, immediate=True):
            for row in corrected:
                field = row["field_name"]
                source = _strip(row["raw_ocr"])
                target = _strip(row["human_corrected_value"])
                if not source or not target:
                    result["skipped"].append({"record_id": row["record_id"], "reason": "EMPTY_VALUE", "detail": {}})
                    continue
                correction = con.execute(
                    """SELECT * FROM correction_records
                       WHERE record_id=? AND approval_status='approved'
                       ORDER BY decision_seq DESC LIMIT 1""",
                    (row["record_id"],),
                ).fetchone()
                if correction is None:
                    result["skipped"].append(
                        {"record_id": row["record_id"], "reason": "MISSING_CORRECTION", "detail": {}}
                    )
                    continue
                if field in FIELD_TO_DICTIONARY:
                    if abbr is None:
                        abbr = _abbr_map(root)
                    dtype = FIELD_TO_DICTIONARY[field]
                    context = None
                    skip_reason = None
                    if dtype == "order":
                        if order_table is None:
                            order_table = _order_prefix_table(root)
                        try:
                            context = _order_context(target, order_table, abbr)
                        except FeedbackError as exc:
                            skip_reason = (exc.code, {"target_value": target})
                    elif dtype == "lens":
                        v, _ = abbr.norm_lens(target)
                        if v != target:
                            skip_reason = ("LENS_GUARD_FAILED", {"target_value": target, "norm_lens": v})
                            rule = _make_rule(
                                "lens_normalization",
                                "镜片目标值不是 norm_lens 的稳定形式，需人工确认后再决定是否形成规则",
                                [field],
                                ["LENS_PARSE_FAIL/LENS_AMBIGUOUS 或镜片守卫失败"],
                                "对目标值运行 norm_lens；只有返回自身才可作为稳定映射目标。",
                                [], [], [], True,
                            )
                            rule["created_at"] = created_at
                            rid = _upsert_rule(con, rule, result["rule"])
                            result["candidates"]["rule"].append(rid)
                        else:
                            context = _lens_context(target, abbr)
                    else:
                        target_family = _family(target)
                        raw_family = _family(source)
                        try:
                            canonical, _ = abbr.norm_requirement(target)
                        except Exception:
                            canonical = target
                        if target_family == "unknown":
                            skip_reason = ("PROCESS_CONTEXT_UNKNOWN", {"target_value": target})
                        elif canonical != target:
                            skip_reason = ("PROCESS_TARGET_NOT_CANONICAL", {"target_value": target, "norm": canonical})
                        elif raw_family != "unknown" and raw_family != target_family:
                            skip_reason = ("PROCESS_FAMILY_CONFLICT", {"raw": source, "target": target})
                            rule = _make_rule(
                                "process_context",
                                "加工缩写跨膜系族，禁止当作同义缩写自动采用",
                                [field],
                                ["膜系族缺失或冲突"],
                                "按防雾/防滑/蓝膜族归类；跨族修正必须人工复核。",
                                [], [], [], True,
                            )
                            rule["created_at"] = created_at
                            rid = _upsert_rule(con, rule, result["rule"])
                            result["candidates"]["rule"].append(rid)
                        else:
                            context = _process_context(target)
                    if skip_reason:
                        result["skipped"].append(
                            {"record_id": row["record_id"], "reason": skip_reason[0], "detail": skip_reason[1]}
                        )
                        result["dictionary"]["skipped"] += 1
                    else:
                        context = dict(context)
                        context["batch_ids"] = [row["batch_id"]]
                        dedupe, context_key = _dictionary_key(dtype, source, target, context)
                        ev = _dictionary_evidence(row, correction)
                        counters = []
                        if dtype == "order":
                            counters = [
                                {"value": r["raw_ocr"], "record_id": r["record_id"],
                                 "note": "同 source 不同 target 的历史修正"}
                                for r in con.execute(
                                    """SELECT raw_ocr, record_id FROM review_records
                                       WHERE field_name=? AND review_status='corrected'
                                         AND raw_ocr=? AND human_corrected_value<>?
                                       ORDER BY record_id LIMIT 20""",
                                    (field, source, target),
                                ).fetchall()
                            ]
                        candidate = {
                            "candidate_id": "dc_" + dedupe[:16],
                            "dictionary_type": dtype,
                            "source_value": source,
                            "target_value": target,
                            "context": context,
                            "context_key": context_key,
                            "dedupe_key": dedupe,
                            "evidence_records": [ev],
                            "counter_examples": counters,
                            "created_at": created_at,
                        }
                        cid = _upsert_dictionary(con, candidate, result["dictionary"], result["skipped"])
                        if cid not in result["candidates"]["dictionary"]:
                            result["candidates"]["dictionary"].append(cid)

                if field in QUANTITY_FIELDS or field == "新片投产":
                    rules = _quantity_rules(row, source, target, correction, con)
                    for rule in rules:
                        rule["created_at"] = created_at
                        rid = _upsert_rule(con, rule, result["rule"])
                        if rid not in result["candidates"]["rule"]:
                            result["candidates"]["rule"].append(rid)

            for row in flagged:
                flags = [f.get("code") for f in _load_json(row["business_rule_flags"], [])]
                field = row["field_name"]
                if field in QUANTITY_FIELDS:
                    source = _strip(row["raw_ocr"])
                    pattern_candidates = _quantity_pattern(source)
                    if pattern_candidates and row["review_status"] != "corrected":
                        rule = _make_rule(
                            "quantity_pattern",
                            "整数内部 0 位被误读为小数点时的通用候选生成规则",
                            [field],
                            sorted({"QTY_FORMAT_INVALID", "QTY_OUT_OF_RANGE"} & set(flags)),
                            "枚举整数内部每个 0 位替换为小数点；仅保留小数部分为 .5 且小于原值的唯一结果；"
                            "无人工修正证据时只登记研究，不套用具体值结论。",
                            [], QUANTITY_COUNTERS, [], True,
                        )
                        rule["created_at"] = created_at
                        rid = _upsert_rule(con, rule, result["rule"])
                        result["candidates"]["rule"].append(rid)
                if "LENS_GUARD_FAILED" in flags or (
                    field == "镜片种类" and row["review_status"] == "corrected" and abbr is not None
                    and abbr.norm_lens(_strip(row["human_corrected_value"]))[0] != _strip(row["human_corrected_value"])
                ):
                    rule = _make_rule(
                        "lens_normalization",
                        "镜片目标值不是 norm_lens 的稳定形式，需人工确认后再决定是否形成规则",
                        [field],
                        ["LENS_PARSE_FAIL/LENS_AMBIGUOUS 或镜片守卫失败"],
                        "对目标值运行 norm_lens；只有返回自身才可作为稳定映射目标。",
                        [], [], [], True,
                    )
                    rule["created_at"] = created_at
                    rid = _upsert_rule(con, rule, result["rule"])
                    result["candidates"]["rule"].append(rid)
                if "PROCESS_FAMILY_CONFLICT" in flags or (
                    field == "加工要求" and row["review_status"] == "corrected"
                    and _family(_strip(row["raw_ocr"])) not in ("unknown", _family(_strip(row["human_corrected_value"])))
                    and _family(_strip(row["human_corrected_value"])) != "unknown"
                ):
                    rule = _make_rule(
                        "process_context",
                        "加工缩写跨膜系族，禁止当作同义缩写自动采用",
                        [field],
                        ["膜系族缺失或冲突"],
                        "按防雾/防滑/蓝膜族归类；跨族修正必须人工复核。",
                        [], [], [], True,
                    )
                    rule["created_at"] = created_at
                    rid = _upsert_rule(con, rule, result["rule"])
                    result["candidates"]["rule"].append(rid)
                order_codes = {"ORDER_NOT_IN_SET", "ORDER_EXPIRED", "ORDER_AMBIGUOUS"}
                if field == "订单编号" and order_codes & set(flags):
                    rule = _make_rule(
                        "order_validity",
                        "订单号命中集合/有效期/歧义标记，需业务规则确认",
                        [field],
                        sorted(order_codes & set(flags)),
                        "只记录标记，不自动改号；人工修正对才可能形成证据。",
                        [], [], [], True,
                    )
                    rule["created_at"] = created_at
                    rid = _upsert_rule(con, rule, result["rule"])
                    result["candidates"]["rule"].append(rid)
                known = {
                    "QTY_FORMAT_INVALID", "QTY_OUT_OF_RANGE", "LENS_PARSE_FAIL", "LENS_AMBIGUOUS",
                    "PROCESS_NO_MATCH", "PROCESS_AMBIGUOUS", "PROCESS_FAMILY_CONFLICT",
                    "ORDER_NOT_IN_SET", "ORDER_EXPIRED", "ORDER_AMBIGUOUS", "VIEW_CONFLICT",
                }
                for code in flags:
                    if code in known or not code:
                        continue
                    rule = _make_rule(
                        "other",
                        f"未识别标记 {code}，仅登记研究",
                        [field],
                        [code],
                        "保留标记原文，等待业务解释。",
                        [], [], [], True,
                    )
                    rule["created_at"] = created_at
                    rid = _upsert_rule(con, rule, result["rule"])
                    result["candidates"]["rule"].append(rid)

            if dry_run:
                raise _Rollback()
    except _Rollback:
        pass

    if dry_run:
        result["candidates"]["dictionary"] = []
        result["candidates"]["rule"] = []
    return result


def _quantity_rules(row, source: str, target: str, correction, con) -> list[dict]:
    flags = [f.get("code") for f in _load_json(row["business_rule_flags"], [])]
    rules = []
    ev = {
        "record_id": row["record_id"],
        "correction_id": correction["correction_id"],
        "batch_id": row["batch_id"],
        "at": correction["timestamp"],
        "reviewer": correction["reviewer"],
        "before": source,
        "after": target,
    }
    pattern_candidates = _quantity_pattern(source)
    if pattern_candidates and target in pattern_candidates:
        rules.append(_make_rule(
            "quantity_pattern",
            "整数内部 0 位被误读为小数点时的通用候选生成规则",
            [row["field_name"]],
            ["QTY_FORMAT_INVALID", "QTY_OUT_OF_RANGE"],
            "枚举整数内部每个 0 位替换为小数点；仅保留小数部分为 .5 且小于原值的唯一结果。",
            [ev],
            QUANTITY_COUNTERS,
            [{"input": source, "expected": target, "note": f"来自 record_id {row['record_id']}"},
             {"input": "100", "expected": [], "note": "无异常标记/无修正，不产候选"},
             {"input": "2005", "expected": [], "note": "同理"}],
            False,
        ))
        return rules
    decimal_like = re.fullmatch(r"\d+\.\d+", source) or re.fullmatch(r"\d+\.\d+", target)
    if decimal_like or "QTY_FORMAT_INVALID" in flags or target != source:
        rules.append(_make_rule(
            "quantity_decimal",
            "数量小数格式修正规则",
            [row["field_name"]],
            flags or ["QUANTITY_DECIMAL"],
            "按小数位合法性校验；非法小数进入人工复核。",
            [ev],
            QUANTITY_COUNTERS,
            [{"input": source, "expected": target, "note": f"来自 record_id {row['record_id']}"},
             {"input": "70.05", "expected": [], "note": "非法小数"}],
            False,
        ))
    return rules
