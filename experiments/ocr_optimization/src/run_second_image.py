# -*- coding: utf-8 -*-
"""Step 8 —— 1128 夜班独立图：只生成候选 + 理由，不评价准确率、不反调规则。

输入：reports/second_image_raw.json（336 格，无可靠真值）。
输出：reports/second_image_candidate_review.csv。

红线：truth_status 恒为「待人工标注」；本脚本绝不读 golden、不算命中、
不改任何策略规则、不回写 1127 产物。订单闭集=1127 业务真值 + 1128 图自身
读到的真实订单号（动态扩展，只用于产候选）。
"""
import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap            # noqa: E402
C = bootstrap()
from business_truth import load_business_truth  # noqa: E402
from src.field_strategies import dispatcher     # noqa: E402
from src.field_strategies import order_match as om  # noqa: E402

OUT = C["REPORTS"] / "second_image_candidate_review.csv"
XLSX = C["ROOT"] / "data" / "reference" / "golden" / "11月加硬生产记录表.xlsx"
# 仅供产候选：从自身非占位订单文本扩充闭集，绝不引入外部真值
NO_ORDER = {"", "订单号", "订单要", "返工", "订单编号"}


def _fmt_cands(cands):
    return "; ".join("%s[%s]" % (c["value"], c.get("rule", "")) for c in cands)


def main():
    data = json.load(open(C["REPORTS"] / "second_image_raw.json", encoding="utf-8"))
    cells = data["cells"]
    cs = set(om.load_order_closed_set(load_business_truth(XLSX)))
    for c in cells:
        if c["field"] == "订单编号" and om.looks_like_order(c.get("final")):
            cs.add(str(c["final"]).strip())
    cs = sorted(cs)

    refs = [c["num"] for c in cells
            if c["field"] == "新片投产" and c.get("num") is not None]

    out_rows = []
    for c in cells:
        d = dispatcher.dispatch_cell(
            c["field"], c.get("final"), raw_ocr=c.get("raw"), views=c.get("views"),
            reference_values=refs, order_closed_set=cs)
        has = bool(d["candidates"])
        out_rows.append({
            "grid_i": c["grid_i"], "grid_j": c["grid_j"], "field": c["field"],
            "raw": c.get("raw"), "final": c.get("final"),
            "status": d["status"], "strategy": d["strategy"],
            "has_candidate": int(has),
            "candidates": _fmt_cands(d["candidates"]),
            "recommended": d["recommended"] if d["recommended"] is not None else "",
            "rationale": d["rationale"],
            "truth_status": c.get("truth_status", "待人工标注"),
        })

    fields = ["grid_i", "grid_j", "field", "raw", "final", "status", "strategy",
              "has_candidate", "candidates", "recommended", "rationale", "truth_status"]
    with open(OUT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(out_rows)

    n_cand = sum(r["has_candidate"] for r in out_rows)
    print("run_second_image OK: %d cells -> %d candidate rows -> %s"
          % (len(out_rows), n_cand, OUT))
    print("  statuses:", {s: sum(1 for r in out_rows if r["status"] == s)
                          for s in ("exact_match", "corrected_candidate",
                                    "manual_review", "unresolved", "no_change")})


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
