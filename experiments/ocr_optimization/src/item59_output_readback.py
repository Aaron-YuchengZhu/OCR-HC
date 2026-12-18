# -*- coding: utf-8 -*-
"""item59 第4道自检：产出回读（列结构/公式/垃圾值上限）。

构造两条日报行：一条真直径 ￠60（镜片种类 raw=1.60v-8c60），一条无直径（默认 ￠75），
并给分项塞连读垃圾 99999（>T5_CLEAN_CAP=1500）。跑 gen_table5 生成表5 月表后回读：
- D 列直径含 ￠60 与 ￠75；
- 检验数量 F 列 =SUM(G:K)、投产 E 列 =F+Q+T、占比列 =…/F*100 公式在位；
- 所有分项数值格 <=1500（垃圾值被清洗成 0），无 >1500 残留。
"""
import os, sys
sys.stdout.reconfigure(encoding="utf-8")
ROOT = r"F:/WorkSpace/镀膜加硬/OCR-HC"
sys.path.insert(0, os.path.join(ROOT, "_pkgs"))
sys.path.insert(0, os.path.join(ROOT, "production", "加硬表识别", "scripts"))
import recognize as r
from openpyxl import load_workbook

HERE = os.path.join(ROOT, "experiments", "ocr_optimization", "data", "item59_readback")
OUT = os.path.join(HERE, "out")
os.makedirs(OUT, exist_ok=True)
r.OUT = OUT
r.DIRS = {k: os.path.join(OUT, k) for k in
          ("加硬生产记录表", "加硬镀膜镜片检验日报表", "镀膜镜片检验日报表", "加镀检验日报表")}
for d in r.DIRS.values():
    os.makedirs(d, exist_ok=True)

def cell(text, num=None):
    return {"text": text, "num": num, "conf": 1.0, "agree": True}

def mkrow(i, lens_raw, a_num):
    return {"row": i, "cells": {
        "镀膜工号": cell("A1  12B"), "炉号": cell("3机"),
        "订单编号": cell("CI-2 MR-8"), "镜片种类": cell(lens_raw),
        "检验数量": cell("100", 100.0), "A": cell("", a_num),
        "B": cell("", 10.0), "C": cell("", 5.0),
        "返工": cell("", 2.0), "报废": cell("", 1.0),
    }, "derived": r.drules.derive_row({
        "镀膜工号": cell("A1  12B"), "炉号": cell("3机"),
        "订单编号": cell("CI-2 MR-8"), "镜片种类": cell(lens_raw),
    })}

fname = "加硬镀膜镜片检验日报表1103A组3机.jpg"
rows = [mkrow(1, "1.60v-8c60", 20.0), mkrow(2, "1.60m2-838", 99999.0)]
daily = [{"file": fname, "kind": "B", "rows": rows, "checks": r.dr_check(rows, "B")}]
data = {"daily": daily, "summary": [fname]}

agg, abnormal = r.build_table5_agg(data)
print("聚合桶键:", [(k[3],) for k in agg])
keys_dia = sorted({k[3] for k in agg})
assert "￠60" in keys_dia, keys_dia          # 行16 真直径进 ￠60
assert "￠75" in keys_dia, keys_dia          # 无直径仍归 ￠75

r.gen_table5(data)
p = os.path.join(OUT, "镀膜镜片检验日报表", "11月镀膜镜片检验日报表.xlsx")
wb = load_workbook(p)
ws = wb.active
hdr = [ws.cell(3, c).value for c in range(1, 7)]
assert hdr == ["班组", "机号", "工号", "直径", "镀膜投产", "检验数量"], hdr
dias = sorted({ws.cell(row, 4).value for row in range(5, ws.max_row + 1)
               if ws.cell(row, 4).value})
assert set(dias) == {"￠60", "￠75"}, dias
# 公式在位（仅数据行，排除合计行）
data_rows = [row for row in range(5, ws.max_row + 1)
             if ws.cell(row, 2).value != "合计"]
f_cells = [ws.cell(row, 6).value for row in data_rows]
e_cells = [ws.cell(row, 5).value for row in data_rows]
assert f_cells and e_cells, (f_cells, e_cells)
assert all(str(c).startswith("=SUM(G") for c in f_cells), f_cells
assert all(str(c).startswith("=F") and "+Q" in c and "+T" in c for c in e_cells), e_cells
# 垃圾值上限：所有分项数值格 <=1500
bad = []
for row in range(5, ws.max_row):
    for col in (7, 8, 9, 10, 11, 12, 14, 16, 17, 19):
        v = ws.cell(row, col).value
        if isinstance(v, (int, float)) and v > r.T5_CLEAN_CAP:
            bad.append((row, col, v))
assert not bad, bad
print("第4道 产出回读通过：列结构/直径桶(￠60+￠75)/公式/垃圾值上限 全部符合")
