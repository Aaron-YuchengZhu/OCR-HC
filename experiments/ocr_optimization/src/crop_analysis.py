# -*- coding: utf-8 -*-
"""网格/切分/坐标/bbox/tight_crop/red_clean 分析工具（只读生产代码，不改）。"""
import numpy as np
import cv2


def grid(image_path=None, img=None, R=None):
    """返回 (img, ys, xs, add, drop)；用生产 lines_v2/fix_lines。"""
    if img is None:
        img = R.imread_u(str(image_path))
    ys, xs0 = R.lines_v2(img)
    xs, add, drop = R.fix_lines(xs0)
    return img, ys, xs, add, drop


def cell_boxes(ys, xs, cols, pad=3):
    """产出所有格子的 (row_i, col_j, field, y0,y1,x0,x1)，坐标含 pad 内缩。"""
    boxes = []
    for i in range(len(ys) - 1):
        for j in range(min(len(cols), len(xs) - 1)):
            y0, y1 = ys[i] + pad, ys[i + 1] - pad
            x0, x1 = xs[j] + pad, xs[j + 1] - pad
            if y1 - y0 < 10 or x1 - x0 < 10:
                continue
            boxes.append(dict(row=i, col=j, field=cols[j],
                              y0=y0, y1=y1, x0=x0, x1=x1,
                              bbox=[int(x0), int(y0), int(x1), int(y1)]))
    return boxes


def ink_bbox(crop, border=4, threshold=150, min_pixels=25):
    """返回墨迹 bbox (x0,y0,x1,y1)；噪点返回 None。与生产 tight_crop 同口径。"""
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    m = (g < threshold).astype(np.uint8)
    m[:border, :] = 0
    m[-border:, :] = 0
    m[:, :border] = 0
    m[:, -border:] = 0
    ys, xs = np.where(m)
    if len(ys) < min_pixels:
        return None
    return (int(xs.min()), int(ys.min()), int(xs.max() + 1), int(ys.max() + 1))


def red_mask(crop):
    """返回红色像素布尔掩码（印刷斜线），与生产 red_clean 同口径。"""
    b, g, r = cv2.split(crop.astype(np.int16))
    return (r - g > 18) & (r - b > 18)


def analyze_crop(crop, R=None):
    """单格结构摘要：尺寸/墨迹率/墨迹 bbox/红像素占比/tight_crop 是否可用。"""
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    bb = ink_bbox(crop)
    return dict(
        shape=list(crop.shape),
        ink_ratio=round(float((g < 160).mean()), 4),
        ink_bbox=bb,
        red_ratio=round(float(red_mask(crop).mean()), 4),
        tight_ok=(R is not None and R.tight_crop(crop) is not None),
    )
