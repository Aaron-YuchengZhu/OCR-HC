# -*- coding: utf-8 -*-
"""Step 7 —— 1127 全量 101 格回归（只读；不重跑 OCR）。

输入：reports/baseline_records.json + golden/11月加硬生产记录表.xlsx（业务真值+owner覆盖）。
输出：artifacts/third_round/results_1127.json（供 evaluate_third_round.py 读）。

两种口径：
  独立：每字段只用本字段策略（订单闭集 / 镜片守卫 / 加工短码 / 数量候选），互不借力。
  组合：经 dispatcher 统一分派，且**只自动采用**订单/加工的唯一候选；镜片守卫与数量
        只产候选（recommended=None）不自动改，交复核。
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap       # noqa: E402
C = bootstrap()
from business_truth import load_business_truth   # noqa: E402
from src.field_strategies import dispatcher as dispatch  # noqa: E402
from src.field_strategies import order_match as om  # noqa: E402
from src.field_strategies import process_match as pm  # noqa: E402

XLSX = C["ROOT"] / "data" / "reference" / "golden" / "11月加硬生产记录表.xlsx"
OUT = C["ARTIFACTS"] / "third_round" / "results_1127.json"
AUTO_FIELDS = ("订单编号", "加工要求")          # 唯一候选可自动采用的字段
REVIEW_ONLY = ("镜片种类", "新片投产", "返工投产")  # 只产候选，不自动改


def build(records, truth, mode):
    """对 101 有真值格逐格产出结构化结果。"""
    cs = om.load_order_closed_set(truth)
    refs = [r["num"] for r in records
            if r["field"] == "新片投产" and r.get("num") is not None]
    out = []
    for r in records:
        row, field = r.get("成品行"), r["field"]
        if row not in truth or field not in truth[row]:
            continue                             # 只评 101 有业务真值格
        base = r.get("final")
        d = dispatch.dispatch_cell(
            field, base, raw_ocr=r.get("raw"), views=r.get("views"),
            reference_values=refs, order_closed_set=cs)
        cand = d["candidates"]
        if mode == "independent":
            # 独立口径：镜片/数量也只产候选（与组合同守 OL→review 红线）
            if field in AUTO_FIELDS:
                rec = d["recommended"]
                status = ("corrected_candidate" if rec is not None and rec != base
                          else d["status"])
            else:
                rec = None
                status = "manual_review" if cand else (
                    "exact_match" if d["status"] == "exact_match" else d["status"])
        else:
            # 组合口径：dispatcher 统一状态；只自动采用 AUTO_FIELDS
            rec = d["recommended"] if field in AUTO_FIELDS else None
            status = d["status"]
            if rec is None and status == "manual_review":
                pass
        out.append({
            "row": row, "field": field, "base": base, "raw_ocr": d["raw_ocr"],
            "truth": truth[row][field], "recommended": rec,
            "chosen": rec if rec is not None else base,
            "candidates": cand, "status": status, "strategy": d["strategy"],
            "rationale": d["rationale"],
        })
    return out


def main():
    data = json.load(open(C["REPORTS"] / "baseline_records.json", encoding="utf-8"))
    records = data["records"]
    truth = load_business_truth(XLSX)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    result = {
        "meta": {
            "image": data["meta"]["image"],
            "truth": str(XLSX),
            "caliber": "业务真值 sheet27 + owner 覆盖层；101 有真值格；不重跑 OCR",
            "auto_adopt_fields": list(AUTO_FIELDS),
            "review_only_fields": list(REVIEW_ONLY),
        },
        "independent": build(records, truth, "independent"),
        "combined": build(records, truth, "combined"),
    }
    json.dump(result, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("run_third_round OK: 101 cells x 2 modes ->", OUT)
    print("  independent statuses:", {s: sum(1 for x in result["independent"] if x["status"] == s)
                                      for s in ("exact_match", "corrected_candidate",
                                                "manual_review", "unresolved", "no_change")})


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
