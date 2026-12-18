# -*- coding: utf-8 -*-
"""Step 3 —— 用 1127 两个数量真错做单元验证（只读 baseline_records.json）。

行6：六视图全读 7005/7OD5，无小数点像素证据 → 只产候选 70.5 + 标复核，不改原值。
行7：视图含 16.5(4票) 与 163.5(2票) → 多数票 16.5 是错的，正确候选 163.5 在票池里，保留。

运行：venv python src/field_strategies/quantity_validation.py
"""
import json, sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]      # experiments/ocr_optimization
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap              # noqa: E402
C = bootstrap()
from src.business_truth import load_business_truth   # noqa: E402
from src.field_strategies.quantity_inference import infer_quantity  # noqa: E402


def _views_of(rec):
    """baseline_records.json 的 views 是 dict{name:{text,conf,...}}，不嵌套 list。"""
    return rec.get("views", {})


def validate(reports=None):
    reports = reports or C["REPORTS"]
    data = json.load(open(reports / "baseline_records.json", encoding="utf-8"))
    recs = data["records"]
    truth = load_business_truth(C["ROOT"] / "data" / "reference" / "golden" / "11月加硬生产记录表.xlsx")
    idx = {(r["成品行"], r["field"]): r for r in recs}

    all_qty = [r for r in recs if r["field"] == "新片投产" and r.get("num") is not None]
    refs = [r["num"] for r in all_qty]

    out = {}
    for row in (6, 7):
        r = idx[(row, "新片投产")]
        res = infer_quantity(r["num"], raw_ocr=r["raw"], views=_views_of(r), reference_values=refs)
        truth_val = truth[row]["新片投产"]
        out[row] = {
            "row": row,
            "raw_ocr": res["raw_ocr"],
            "base": res["base"],
            "business_truth": truth_val,
            "view_votes": res["view_votes"],
            "candidates": res["candidates"],
            "truth_candidate_present": any(
                abs(c["value"] - float(truth_val)) < 0.01 for c in res["candidates"]),
            "base_unchanged": res["base"] == r["num"] and res["raw_ocr"] == r["raw"],
            "needs_review": res["needs_review"],
        }
    return out


def _demo():
    out = validate()
    r6, r7 = out[6], out[7]

    # 行6：只产候选 + 复核，原值保留
    assert r6["base"] == 7005.0 and r6["raw_ocr"] == "7005"
    assert r6["base_unchanged"] is True
    assert r6["truth_candidate_present"] is True, r6
    c6 = [c for c in r6["candidates"] if abs(c["value"] - 70.5) < 0.01]
    assert c6, r6["candidates"]
    assert r6["needs_review"] is True

    # 行7：多视图候选保留，163.5(2票) 在候选池，原值 16.5 保留
    assert r7["base"] == 16.5 and r7["raw_ocr"] == "16.5"
    assert r7["base_unchanged"] is True
    assert r7["truth_candidate_present"] is True, r7
    votes = {v["value"]: v["votes"] for v in r7["view_votes"]}
    assert votes.get(16.5) == 4 and votes.get(163.5) == 2, votes
    assert r7["needs_review"] is True

    print("quantity_validation OK: row6 7005->[70.5 candidate, base kept], "
          "row7 16.5(base kept)+163.5(2 votes candidate); both baseline values unchanged")


if __name__ == "__main__":
    _demo()
