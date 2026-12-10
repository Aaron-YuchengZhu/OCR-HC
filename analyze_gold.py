# -*- coding: utf-8 -*-
"""用用户标注的金标准（1127夜班.xlsx 行30-46）量化文本列识别差距。"""
import sys, json
sys.stdout.reconfigure(encoding="utf-8")
from openpyxl import load_workbook

wb = load_workbook('output/加硬生产记录表/生产记录表1127夜班.xlsx')
ws = wb.active
COLS = ['订单编号', '镜片种类', '加工要求', '新片投产', '返工投产', '旋涂',
        '打底', '加硬合格', '垃圾点', '加硬报废', '返工退膜', '留片',
        '送一部事检不良', '备注']
gold = []
for r in range(30, 47):
    gold.append([ws.cell(row=r, column=c).value for c in range(1, 15)])

d = json.load(open('all_data.json', encoding='utf-8'))
h = d['hard'][0]  # 生产记录表1127夜班

print("表头 班组/记录人: 我=Z/耶供3强  金标=E/邵洪强")
print("=" * 100)
idx_text = {0: '订单', 1: '镜片种类', 2: '加工要求'}
hit = {k: 0 for k in idx_text.values()}
total = 0
for i, row in enumerate(h['rows'][:17]):
    cur = []
    for j, col in enumerate(COLS):
        cell = row['cells'].get(col, {})
        v = cell.get('num')
        if v is None:
            v = cell.get('text')
        cur.append(v)
    total += 1
    print("行%2d | 镜片  我:%-16s 金:%-18s %s" %
          (i + 5, str(cur[1])[:16], str(gold[i][1])[:18],
           "✓" if str(cur[1]) == str(gold[i][1]) else "✗"))
    print("     | 加工  我:%-16s 金:%-18s %s" %
          (str(cur[2])[:16], str(gold[i][2])[:18],
           "✓" if str(cur[2]) == str(gold[i][2]) else "✗"))
    print("     | 订单  我:%-14s 金:%-14s" %
          (str(cur[0])[:14], str(gold[i][0])[:14]))
    for j, name in idx_text.items():
        if str(cur[j]) == str(gold[i][j]):
            hit[name] += 1
print("=" * 100)
print("文本列精确命中: 订单 %d/%d, 镜片种类 %d/%d, 加工要求 %d/%d" %
      (hit['订单'], total, hit['镜片种类'], total, hit['加工要求'], total))

# 数字列差异（只看投产/合格/垃圾/报废/返工退膜）
print("\n数字列差异（投产=新片/返工，合格，垃圾，报废，返工退膜）:")
numcols = [3, 4, 7, 8, 9, 10]
for i, row in enumerate(h['rows'][:17]):
    diffs = []
    for j in numcols:
        cell = row['cells'].get(COLS[j], {})
        v = cell.get('num')
        g = gold[i][j]
        gv = float(g) if isinstance(g, (int, float)) else None
        if (v is None) != (gv is None) or (v is not None and gv is not None and abs(v - gv) > 0.01):
            diffs.append("%s 我:%s 金:%s" % (COLS[j], v, g))
    if diffs:
        print("  行%2d: %s" % (i + 5, "; ".join(diffs)))
