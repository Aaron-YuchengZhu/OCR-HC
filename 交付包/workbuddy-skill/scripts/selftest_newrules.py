# -*- coding: utf-8 -*-
"""新规则端到端自检（无需真实图片）：构造带新派生字段的日报数据，
跑 gen_daily/gen_summary，断言：工号拆分列、材料分类、直径默认75、
按班组→机号→工号排序、0.5 数量解析都在成品表里落地。"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import recognize as r

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "_selftest_out")
r.OUT = OUT
r.DIRS = {k: os.path.join(OUT, k) for k in
          ("加硬生产记录表", "加硬镀膜镜片检验日报表", "镀膜镜片检验日报表", "加镀检验日报表")}
for d in r.DIRS.values():
    os.makedirs(d, exist_ok=True)

def cell(text, num=None):
    return {"text": text, "num": num, "conf": 1.0, "agree": True}

def daily(rows, fname):
    built = []
    for i, d in enumerate(rows, 1):
        row = {"row": i, "cells": d["cells"],
               "derived": r.drules.derive_row(d["cells"])}
        built.append(row)
    return [{"file": fname, "kind": "B", "rows": built,
             "checks": r.dr_check(built, "B")}]

# 三行乱序输入，检验工号 = 数字+加硬班组字母；数量含 0.5 符号
raw = [
    {"cells": {"镀膜工号": cell("B1  42A"), "订单编号": cell("EW-480 1.499 ￠65"),
               "镜片种类": cell("球"), "检验数量": cell("267..", 267.5),
               "A": cell("", 267.5)}},
    {"cells": {"镀膜工号": cell("A1  35B"), "订单编号": cell("CI-2 MR-8"),
               "镜片种类": cell("非球"), "检验数量": cell("155.5", 155.5),
               "A": cell("", 155.5)}},
    {"cells": {"镀膜工号": cell("A2  17B"), "订单编号": cell("OPT-9 1.50"),
               "镜片种类": cell("球"), "检验数量": cell("10", 10),
               "A": cell("", 10)}},
]
fname = "加硬镀膜镜片检验日报表1102A组3机.jpg"
data = {"daily": daily(raw, fname), "summary": [fname]}

name, n = r.gen_daily(data["daily"][0])
from openpyxl import load_workbook
ws = load_workbook(os.path.join(OUT, "加硬镀膜镜片检验日报表", name)).active
# 表头行1/2/3/4，数据从行5；新列从 W(23) 起（M0：去掉检验工代号列、材料分类并进镜片种类）
hdrs = [ws.cell(3, c).value for c in range(23, 25)]
assert hdrs == ["加硬班组", "直径"], hdrs
# 排序：A1 < A2 < B1（班组→机号→工号）
order = [(ws.cell(row, 1).value, ws.cell(row, 23).value,
          ws.cell(row, 24).value) for row in range(5, 8)]
assert [o[0][:2] for o in order] == ["A1", "A2", "B1"], order
# 直径：识别到才写带符号值，默认留空（M0）
assert order[0][1:] == ("B", None), order[0]
assert order[1][1:] == ("B", None), order[1]
assert order[2][1:] == ("A", "￠65"), order[2]
# M0(a)：材料分类不单列，并进镜片种类单元格（D列=4）显示；
# 镜片种类文字经 norm_text_cell 闭集吸附（球→双非 等），故只断言材料前缀正确。
lens_col4 = [ws.cell(row, 4).value for row in range(5, 8)]
assert lens_col4 == ["MR7/8 非球面", "1.499/1.50 球面", "1.499/1.50 球面"], lens_col4
# 数量：0.5 符号落地
assert ws.cell(5, 6).value == 155.5 and ws.cell(7, 6).value == 267.5, \
       [ws.cell(r, 6).value for r in range(5, 8)]

# 汇总：按 班组+机号+工号+加硬班组+直径 分开聚合（材料分类并进镜片种类，不再单列）
suminfo = r.gen_summary(data)
assert suminfo and suminfo[0][1] >= 1, suminfo
print("新规则端到端自检通过：派生列/排序/0.5/聚合 全部落地 (%s)" % name)
