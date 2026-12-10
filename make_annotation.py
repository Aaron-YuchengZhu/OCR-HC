# -*- coding: utf-8 -*-
"""生成待人工标注模板：把 OCR 原文 + 规则推断并排列出来，人只填「正确值」列。

- 全量模板：所有非空文本格（hard 336 + daily 1194 = 1530），conf/agree 列标出低置信。
- 优先模板：只列低置信或规则推断不确定的格，先标这些收益最大。
用法：python make_annotation.py
"""
import sys, os, json, csv
sys.stdout.reconfigure(encoding="utf-8")
import abbr_map as am

ROOT = os.path.dirname(os.path.abspath(__file__))
d = json.load(open(os.path.join(ROOT, "all_data.json"), encoding="utf-8"))
ANNO = os.path.join(ROOT, "标注")
os.makedirs(ANNO, exist_ok=True)

FIELDS = {
    "订单编号": am.norm_order,
    "镜片种类": lambda s: am.norm_lens(s)[0],
    "加工要求": lambda s: am.norm_requirement(s)[0],
}

head = ["类别", "照片文件", "行号", "字段", "OCR原文", "规则推断", "推断确定", "置信", "多视图一致", "正确值(人工填)"]
rows_all, rows_priority = [], []

for grp in ("hard", "daily"):
    for sh in d[grp]:
        for r in sh.get("rows", []):
            cells = r["cells"]
            for key, fn in FIELDS.items():
                c = cells.get(key) or {}
                raw = c.get("text")
                if not raw:
                    continue
                guess = fn(raw) if isinstance(raw, str) else str(raw)
                conf = c.get("conf", 1)
                agree = c.get("agree", True)
                certain = (key == "订单编号" and guess != raw) or \
                          (key == "镜片种类" and am.norm_lens(raw)[1]) or \
                          (key == "加工要求" and am.norm_requirement(raw)[1])
                row = [grp, sh["file"], r["row"], key, raw, guess,
                       "是" if certain else "否", conf, "是" if agree else "否", ""]
                rows_all.append(row)
                # 优先 = OCR 本身不可靠的格（低置信/多视图不一致）。
                # 真实订单号原样保留虽 certain=否，但无需人标，排除。
                if conf < 0.7 or not agree:
                    rows_priority.append(row)

for name, rows in (("标注_全量.csv", rows_all), ("标注_优先.csv", rows_priority)):
    with open(os.path.join(ANNO, name), "w", encoding="utf-8-sig", newline="") as fp:
        w = csv.writer(fp)
        w.writerow(head)
        w.writerows(rows)
    print("%s: %d 行" % (name, len(rows)))

with open(os.path.join(ANNO, "标注说明.md"), "w", encoding="utf-8") as fp:
    fp.write("# 人工标注说明\n\n")
    fp.write("目标：标注「正确值(人工填)」一列。其余列是 OCR 原文和规则推断，供参考。\n\n")
    fp.write("- `标注_优先.csv`（%d 行）：低置信/多视图不一致/规则推断不确定的格，**先标这个**，收益最大。\n" % len(rows_priority))
    fp.write("- `标注_全量.csv`（%d 行）：所有非空文本格，标完可训练/微调专用模型。\n\n" % len(rows_all))
    fp.write("## 怎么标\n\n")
    fp.write("1. 打开 CSV（Excel/WPS），对照 `源素材/手写生产表/` 里的原照片。\n")
    fp.write("2. 只填最后一列「正确值(人工填)」——照原图写，不要照「规则推断」抄。\n")
    fp.write("3. 看不清就留空，不要猜。\n")
    fp.write("4. 标完把文件发回，我用它做 few-shot / 微调。\n\n")
    fp.write("## 列含义\n\n")
    fp.write("| 列 | 说明 |\n| --- | --- |\n")
    fp.write("| OCR原文 | rapidocr 从照片读出的原始文本 |\n")
    fp.write("| 规则推断 | abbr_map.py 用闭集+金标准映射推断的标准写法（可能错，仅供参考） |\n")
    fp.write("| 推断确定 | 是=有闭集依据；否=原样保留/存疑 |\n")
    fp.write("| 置信 | OCR 三视图投票的置信度，<0.7 为重点 |\n")
    fp.write("| 多视图一致 | 三种裁剪方式是否读出同一个值，否=需重点核对 |\n")
print("DONE -> 标注/")
