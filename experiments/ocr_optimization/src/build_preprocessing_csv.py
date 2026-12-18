# -*- coding: utf-8 -*-
"""从 preprocessing_raw.json 生成 reports/preprocessing_comparison.csv。"""
import csv
import json
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
d = json.loads((HERE / "reports" / "preprocessing_raw.json").read_text(encoding="utf-8"))
cells = d["cells"]
truth_cells = [c for c in cells if c["business"] is not None]  # 101 格有业务真值
V = d["meta"]["variants"]
MP = d["meta"]["mapping"]
ERR = {(6, "新片投产", "70.5"), (7, "新片投产", "163.5"),
       (12, "订单编号", "EW-480"), (21, "镜片种类", "1.60MR-8球")}

with (HERE / "reports" / "preprocessing_comparison.csv").open("w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(["方案", "对应首轮命名", "原始OCR", "置信度", "最终值", "对4真错是否纠对",
                "原本正确被弄坏数", "新增纠对数", "误纠例子", "结论"])
    for v in V:
        fixed_errs = []
        broken = []
        newly = []
        for c in truth_cells:
            x = c["variants"][v]
            key = (c["成品行"], c["field"], str(c["business"]))
            if key in ERR and x["hit"]:
                fixed_errs.append("%s/%s" % (key[0], key[1]))
            if c["baseline_hit"] and not x["hit"]:
                broken.append("行%s %s: %r→%r (真值%r)" %
                              (c["成品行"], c["field"], c["baseline_final"], x["final"], c["business"]))
            if not c["baseline_hit"] and x["hit"]:
                newly.append("行%s %s: %r→%r" %
                             (c["成品行"], c["field"], c["baseline_final"], x["final"]))
        # 该方案对 4 真错的逐格结果（每格一行明细也写进结论）
        detail = []
        for row, field, tv in sorted(ERR):
            c = next((c for c in cells if c["成品行"] == row and c["field"] == field), None)
            if c:
                x = c["variants"][v]
                detail.append("%s/%s:%s→%r(%s)" %
                              (row, field, c["baseline_final"], x["final"], "对" if x["hit"] else "错"))
        mp = MP[v]
        conclusion = "; ".join(detail)
        w.writerow([v + " " + mp[0], mp[1] or "首轮无对应(新增)", "", "", "",
                    "纠对%d/4 [%s]" % (len(fixed_errs), ",".join(fixed_errs) or "无"),
                    len(broken), len(newly),
                    " | ".join(broken[:4]), conclusion])

    # 追加：4 真错 × 各方案逐格明细（原始OCR/置信度/最终值）
    w.writerow([])
    w.writerow(["=== 4 真错逐格明细（原始OCR=单次best视图文本） ==="])
    w.writerow(["成品行", "字段", "业务真值", "基线final", "方案", "原始OCR", "置信度", "最终值", "是否纠对", "图像路径"])
    for row, field, tv in sorted(ERR):
        c = next((c for c in cells if c["成品行"] == row and c["field"] == field), None)
        if not c:
            continue
        for v in V:
            x = c["variants"][v]
            w.writerow([row, field, tv, c["baseline_final"], v, x["raw"], x["conf"], x["final"],
                        "是" if x["hit"] else "否", x["image"]])
print("wrote reports/preprocessing_comparison.csv")
