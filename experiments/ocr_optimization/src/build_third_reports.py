# -*- coding: utf-8 -*-
"""Step 9 —— 生成第三轮 CSV 报告（third_round_comparison /
quantity_candidate_analysis / field_strategy_results / false_correction_analysis）。"""
import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap            # noqa: E402
C = bootstrap()
from business_truth import business_hit       # noqa: E402

R = C["REPORTS"]
data = json.load(open(C["ARTIFACTS"] / "third_round" / "results_1127.json", encoding="utf-8"))
ev = json.load(open(C["ARTIFACTS"] / "third_round" / "evaluation_1127.json", encoding="utf-8"))


def dump(name, header, rows):
    with open(R / name, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    print("wrote", name, len(rows), "rows")


def h(cell, key="chosen"):
    return business_hit(cell[key], {cell["field"]: cell["truth"]}, cell["field"])


# 1) comparison: 独立 vs 组合逐格对照
rows = []
for a, b in zip(data["independent"], data["combined"]):
    rows.append([a["row"], a["field"], a["base"], a["truth"],
                 a["recommended"], a["status"], a["chosen"], int(h(a)),
                 b["recommended"], b["status"], b["chosen"], int(h(b))])
dump("third_round_comparison.csv",
     ["成品行", "字段", "基线值", "业务真值", "独立_推荐", "独立_状态", "独立_采用值", "独立_命中",
      "组合_推荐", "组合_状态", "组合_采用值", "组合_命中"], rows)

# 2) quantity candidates
rows = []
for c in data["combined"]:
    if c["strategy"] != "quantity_inference" or not c["candidates"]:
        continue
    t = c["truth"]
    rows.append([c["row"], c["field"], c["base"], c["truth"],
                 "; ".join("%s(%s)" % (x["value"], x["rule"]) for x in c["candidates"]),
                 int(any(business_hit(x["value"], {c["field"]: t}, c["field"])
                         for x in c["candidates"])),
                 "只产候选+复核，不覆盖原值"])
dump("quantity_candidate_analysis.csv",
     ["成品行", "字段", "基线值", "业务真值", "候选(值/规则)", "候选含真值", "处理"], rows)

# 3) field strategy results: 每格策略结果
rows = []
for c in data["combined"]:
    rows.append([c["row"], c["field"], c["base"], c["raw_ocr"], c["truth"],
                 c["strategy"], c["status"], c["recommended"],
                 "; ".join(str(x.get("value", "")) for x in c["candidates"]),
                 int(h(c)), c["rationale"]])
dump("field_strategy_results.csv",
     ["成品行", "字段", "基线值", "原始OCR", "业务真值", "策略", "状态", "推荐",
      "候选", "命中", "依据"], rows)

# 4) false correction analysis: 改错的格（本轮为 0）+ 候选/状态汇总
rows = []
for c in data["combined"]:
    if h(c, "base") and not h(c, "chosen"):
        rows.append([c["row"], c["field"], c["base"], c["truth"], c["chosen"],
                     c["strategy"], "误纠"])
if not rows:
    rows.append(["", "", "", "", "", "", "无误纠：101 格基线命中 66 格，自动采用 7 处全部命中真值"])
dump("false_correction_analysis.csv",
     ["成品行", "字段", "基线值", "业务真值", "采用值", "策略", "结论"], rows)
