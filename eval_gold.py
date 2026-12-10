# -*- coding: utf-8 -*-
"""用用户逐字核对的金标准量化规范化器命中率（硬编码，不读任何生成文件）。

金标准来源：用户 2026-12-09 在 生产记录表1127夜班.xlsx 行30-46 的手写标注，
逐字记录在对话 b4 摘要中。数字列的5处修正也来自该标注。
"""
import sys, json
sys.stdout.reconfigure(encoding="utf-8")
import abbr_map as am

# (订单, 镜片, 加工) —— 用户手写标注，非 OCR 生成
GOLD = [
    ("订单号", "1.60MR-8非", "HCT"),
    ("订单号", "1.67MR-10非球", "防雾膜PSH-HT"),
    ("订单号", "1.6MR-8球Plus", "PEM"),
    ("订单号", "1.67MR-10非球", "防雾PEM"),
    ("订单号", "1.60MR-8非", "PSH-HT"),
    ("VZ订单号", "1.67MR-7非 uv400", "PEM"),
    ("J0P2611039", "1.60MR-8球模Plus", "PHC"),
    ("EW-480", "1.60MR-8非球Plus", "蓝膜PSH"),
    ("CI-148", "1.67MR-10非球", "PSH"),
    ("订单号", "1.60MR-8球UVPlus", "防雾膜PSH-HT"),
    ("订单号", "1.60MR-8球", "防雾膜PSH-HT"),
    ("订单号", "1.60MR-8球60", "SH-HT"),
    ("订单号", "1.60MR-8", "SH"),
    ("订单号", "1.67MR-7非", "SH-HT"),
    ("订单号", "1.60MR-8球", "蓝SH"),
    ("OPT-595", "1.60MR-8球", "特殊EMI"),
    ("返工", "1.60MR-8球", "EMI"),
]

d = json.load(open('all_data.json', encoding='utf-8'))
h = d['hard'][0]
hit_l = hit_r = hit_o = conf_l = conf_r = 0
n = 0
for row in h['rows'][:17]:
    raw = {k: (v.get('text') or '') for k, v in row['cells'].items()}
    ordv = am.norm_order(raw.get('订单编号'))
    lensv, lc = am.norm_lens(raw.get('镜片种类'))
    reqv, rc = am.norm_requirement(raw.get('加工要求'))
    go, gl, gr = GOLD[n]
    print('行%d 镜片 我:%-18s 金:%-18s %s' %
          (n+5, str(lensv)[:18], gl[:18], '✓' if str(lensv) == gl else '✗'))
    print('   加工 我:%-16s 金:%-16s %s' %
          (str(reqv)[:16], gr[:16], '✓' if str(reqv) == gr else '✗'))
    print('   订单 我:%-14s 金:%-14s %s' %
          (str(ordv)[:14], go[:14], '✓' if str(ordv) == go else '✗'))
    hit_l += 1 if str(lensv) == gl else 0
    hit_r += 1 if str(reqv) == gr else 0
    hit_o += 1 if str(ordv) == go else 0
    conf_l += 1 if lc else 0
    conf_r += 1 if rc else 0
    n += 1
print('=' * 70)
print('镜片种类 %d/%d (有把握 %d)  加工要求 %d/%d (有把握 %d)  订单 %d/%d' %
      (hit_l, n, conf_l, hit_r, n, conf_r, hit_o, n))
