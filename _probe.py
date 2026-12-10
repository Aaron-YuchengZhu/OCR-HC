# -*- coding: utf-8 -*-
import sys, os, glob
sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "_pkgs"))
import cv2, numpy as np
import hard_check as hc

def daily_hlines(img):
    """稳健横线检测：纵向膨胀容忍倾斜 + 横向开运算排除文字。"""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bw = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                               cv2.THRESH_BINARY_INV, 31, 12)
    h, w = bw.shape
    d = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 11)))
    m = cv2.morphologyEx(d, cv2.MORPH_OPEN,
                         cv2.getStructuringElement(cv2.MORPH_RECT, (max(200, w//12), 1)))
    proj = (m > 0).sum(axis=1).astype(float)
    thr = max(proj.max() * 0.3, w * 0.10)
    peaks = [y for y in range(3, len(proj)-3)
             if proj[y] >= proj[y-1] and proj[y] > proj[y+1] and proj[y] > thr]
    merged = []
    for y in peaks:
        if merged and y - merged[-1] < 20:
            merged[-1] = y if proj[y] > proj[merged[-1]] else merged[-1]
        else:
            merged.append(y)
    return sorted(merged), round(thr)

files = sorted(glob.glob(os.path.join(ROOT, "源素材", "手写生产表", "检验日报表", "*.jpg")))
fail = 0
for f in files:
    img = hc.imread_u(f)
    ys0, xs0 = hc.lines_v2(img)
    ys, thr = daily_hlines(img)
    name = os.path.basename(f)
    ok = len(ys) >= 8
    if not ok:
        fail += 1
    print("%-32s ysOLD=%2d ysNEW=%2d thr=%5d %s" %
          (name, len(ys0), len(ys), thr, "" if ok else "  <<< LOW"))
print("LOW count =", fail, "/", len(files))
