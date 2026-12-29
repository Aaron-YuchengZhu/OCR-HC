"""识别效果量化：记忆命中率、核对前预填准确率、OCR / VLM 候选对比。

口径说明：
- 只基于已决策记录（confirmed / corrected / keep_original）评估；memory_blocklist 中的
  错位批次标注既不计入真值，也不计入统计，避免污染指标。
- 「核对前预填准确率」复现前端 prefillFor 的 pending 分支（人工纠错记忆 > 其它非
  VLM/golden 候选 > 数字规则 > raw_ocr），再与最终人工真值 final_value 比对；不采用
  已决策格直接回填 final_value 的分支，否则会得到虚假的 100%。
- VLM / golden 自动候选不参与自动预填（VLM 命中率约 8%、golden 整表标注存在系统性
  行列错位），只作参考 chip；其命中率在 by_source 中单独统计。
- 「OCR 基线」= raw_ocr 与 final_value 的归一一致率；两者之差即反馈闭环带来的净增益。
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

from . import memory as memory_mod

DECIDED = ("confirmed", "corrected", "keep_original")
EMPTY_TOKENS = {"", "na", "null", "none", "-", "--", "/", "\\", "空"}
_NUM_LIKE = re.compile(r"^-?\d+(?:\.\d+)?$")
_NUM_CANON = re.compile(r"^(-?\d+)(?:\.0+|\.5)?$")


def _pct(hit: int, total: int) -> float | None:
    return round(hit * 100.0 / total, 2) if total else None


def _rate(hit: int, total: int) -> dict:
    return {"hit": hit, "total": total, "accuracy": _pct(hit, total)}


def _canonical(text, field_type: str) -> str:
    """归一比较：空值等价、数字按数值而非字符串比较、文本忽略大小写与空白。"""
    s = str(text if text is not None else "").strip().lower()
    if s in EMPTY_TOKENS:
        return ""
    if field_type == "number":
        m = _NUM_CANON.fullmatch(s)
        if m:
            return f"num:{float(s)}"
    return "str:" + "".join(s.split())


def _is_numeric_like(s) -> bool:
    return bool(_NUM_LIKE.fullmatch(str(s if s is not None else "").strip()))


def _number_rule_suggestion(raw, field_type: str) -> str | None:
    """与 app.js numberRuleSuggestion 保持一致（数字格整数尾点/0 → x.5）。"""
    if field_type != "number":
        return None
    s = str(raw or "").strip().replace("，", ".").replace("·", ".").replace("O", "0").replace("o", "0")
    s = s.replace("l", "1").replace("I", "1")
    if s == "." or re.fullmatch(r"0(?:\.+|[^\d.]*)", s):
        return "0.5"
    m = re.fullmatch(r"(\d+)(?:\.{2,}|氵|シ|：|;|；|。|\.)\s*", s)
    if m:
        return str(float(m.group(1)) + 0.5)
    return None


def _parse_candidates(raw) -> list[dict]:
    try:
        cands = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [c for c in cands if isinstance(c, dict)] if isinstance(cands, list) else []


def _non_empty(c: dict) -> bool:
    v = c.get("value")
    return v is not None and str(v) != ""


def _last_match(cands: list[dict], predicate) -> dict | None:
    for c in reversed(cands):
        if predicate(c):
            return c
    return None


def _source_group(source: str) -> str:
    s = str(source or "")
    if s.startswith("memory:"):
        return "memory"
    if s.startswith("vlm:"):
        return "vlm"
    if s.startswith("dict:") or s.startswith("golden"):
        return "dict"
    return s or "other"


def _prefill(row: sqlite3.Row, cands: list[dict]) -> tuple[str, str]:
    """复现 app.js prefillFor 的 pending 分支，返回 (预填值, 来源分组)。

    VLM / golden 自动候选不参与自动预填（实测 VLM 命中率仅约 8%、golden 整表标注存在
    系统性行列错位），只作参考 chip；其命中率仍在 by_source 中单独统计。
    """
    mem = _last_match(cands, lambda c: _non_empty(c) and str(c.get("source", "")).startswith("memory:"))

    def _auto(c: dict) -> bool:
        src = str(c.get("source", ""))
        if not _non_empty(c):
            return False
        return not (src.startswith("vlm:") or src.startswith("golden"))

    chosen = mem or _last_match(cands, _auto)
    field_type = str(row["field_type"] or "")
    if chosen and not (field_type == "text" and _is_numeric_like(chosen.get("value"))):
        return str(chosen.get("value")), _source_group(chosen.get("source"))
    rule = _number_rule_suggestion(row["raw_ocr"], field_type)
    if rule:
        return rule, "number_rule"
    return str(row["raw_ocr"] if row["raw_ocr"] is not None else ""), "raw_ocr"


def accuracy_stats(
    con: sqlite3.Connection,
    project_root: Path | None = None,
    *,
    batch_id: str | None = None,
    exclude_blocked: bool = True,
) -> dict:
    """计算效果指标；project_root 仅用于与 memory.stats 保持接口一致。"""
    marks = ",".join("?" for _ in DECIDED)
    where = [f"r.review_status IN ({marks})"]
    params: list = list(DECIDED)
    if batch_id:
        where.append("r.batch_id = ?")
        params.append(batch_id)
    if exclude_blocked:
        where.append("NOT EXISTS (SELECT 1 FROM memory_blocklist b WHERE b.record_id = r.record_id)")
    rows = con.execute(
        f"""SELECT r.record_id, r.batch_id, r.field_name, r.field_type, r.raw_ocr,
                   r.rule_value, r.final_value, r.review_status, r.suggested_candidates
            FROM review_records r
            WHERE {' AND '.join(where)}
            ORDER BY r.reviewed_at, r.decision_seq, r.record_id""",
        params,
    ).fetchall()
    blocked = con.execute(
        "SELECT COUNT(*) FROM memory_blocklist"
    ).fetchone()[0] if exclude_blocked else 0

    total = len(rows)
    raw_hit = prefill_hit = corrected = 0
    prefill_by_source: dict[str, dict[str, int]] = defaultdict(lambda: {"hit": 0, "total": 0})
    cand_by_source: dict[str, dict[str, int]] = defaultdict(
        lambda: {"present": 0, "first_hit": 0, "any_hit": 0}
    )
    by_field: dict[str, dict[str, int]] = defaultdict(
        lambda: {"total": 0, "raw_hit": 0, "prefill_hit": 0, "corrected": 0}
    )

    for r in rows:
        truth = _canonical(r["final_value"], r["field_type"])
        raw_ok = _canonical(r["raw_ocr"], r["field_type"]) == truth
        cands = _parse_candidates(r["suggested_candidates"])
        pref_val, pref_src = _prefill(r, cands)
        pref_ok = _canonical(pref_val, r["field_type"]) == truth

        raw_hit += int(raw_ok)
        prefill_hit += int(pref_ok)
        corrected += int(r["review_status"] == "corrected")
        prefill_by_source[pref_src]["total"] += 1
        prefill_by_source[pref_src]["hit"] += int(pref_ok)

        seen_sources: set[str] = set()
        for idx, c in enumerate(cands):
            src = _source_group(c.get("source"))
            if not _non_empty(c):
                continue
            hit = _canonical(c.get("value"), r["field_type"]) == truth
            cand_by_source[src]["present"] += 1
            if idx == 0:
                cand_by_source[src]["first_hit"] += int(hit)
            if src not in seen_sources:
                seen_sources.add(src)
                cand_by_source[src]["any_hit"] += int(hit)

        f = str(r["field_name"] or "")
        by_field[f]["total"] += 1
        by_field[f]["raw_hit"] += int(raw_ok)
        by_field[f]["prefill_hit"] += int(pref_ok)
        by_field[f]["corrected"] += int(r["review_status"] == "corrected")

    mem = memory_mod.exact_memory_map(con)
    p_where = ["review_status = 'pending'"]
    p_params: list = []
    if batch_id:
        p_where.append("batch_id = ?")
        p_params.append(batch_id)
    pending = con.execute(
        f"SELECT record_id, field_name, raw_ocr FROM review_records WHERE {' AND '.join(p_where)}",
        p_params,
    ).fetchall()
    pending_matched = sum(
        1 for r in pending if (str(r["field_name"] or ""), memory_mod._norm(r["raw_ocr"])) in mem
    )

    memory_cands = cand_by_source.get("memory", {"present": 0, "first_hit": 0, "any_hit": 0})
    vlm_cands = cand_by_source.get("vlm", {"present": 0, "first_hit": 0, "any_hit": 0})

    by_source = {
        src: {
            "present": v["present"],
            "first_hit": v["first_hit"],
            "first_hit_rate": _pct(v["first_hit"], v["present"]),
            "any_hit": v["any_hit"],
            "any_hit_rate": _pct(v["any_hit"], v["present"]),
        }
        for src, v in sorted(cand_by_source.items())
    }
    field_out = {
        f: {
            **_rate(v["raw_hit"], v["total"]),
            "prefill": _rate(v["prefill_hit"], v["total"]),
            "gain": round((v["prefill_hit"] - v["raw_hit"]) * 100.0 / v["total"], 2) if v["total"] else None,
            "corrected": v["corrected"],
            "correction_rate": _pct(v["corrected"], v["total"]),
        }
        for f, v in sorted(by_field.items(), key=lambda kv: -kv[1]["total"])
    }

    raw_rate = _pct(raw_hit, total)
    pref_rate = _pct(prefill_hit, total)
    return {
        "scope": {
            "batch_id": batch_id,
            "decided_records": total,
            "blocked_records": blocked,
            "exclude_blocked": exclude_blocked,
        },
        "overall": {
            "raw_ocr": _rate(raw_hit, total),
            "prefill": _rate(prefill_hit, total),
            "gain": round(pref_rate - raw_rate, 2) if pref_rate is not None and raw_rate is not None else None,
            "corrected": corrected,
            "correction_rate": _pct(corrected, total),
            "prefill_by_source": {
                src: _rate(v["hit"], v["total"])
                for src, v in sorted(prefill_by_source.items(), key=lambda kv: -kv[1]["total"])
            },
        },
        "memory": {
            "entries": len(mem),
            "pending_total": len(pending),
            "pending_matched": pending_matched,
            "coverage": _pct(pending_matched, len(pending)),
            "decided_with_memory": memory_cands["present"],
            "decided_memory_hit": memory_cands["any_hit"],
            "hit_rate": _pct(memory_cands["any_hit"], memory_cands["present"]),
            "first_hit_rate": _pct(memory_cands["first_hit"], memory_cands["present"]),
        },
        "vlm": {
            "decided_with_vlm": vlm_cands["present"],
            "decided_vlm_hit": vlm_cands["any_hit"],
            "hit_rate": _pct(vlm_cands["any_hit"], vlm_cands["present"]),
            "first_hit_rate": _pct(vlm_cands["first_hit"], vlm_cands["present"]),
        },
        "by_source": by_source,
        "by_field": field_out,
        "note": (
            "核对前预填准确率 = 模拟 pending 状态下复核框预填值与最终人工真值的一致率"
            "（人工纠错记忆 > 其它非 VLM/golden 候选 > 数字规则 > raw_ocr）；"
            "VLM / golden 候选只作参考 chip，不自动预填。"
        ),
    }
