# -*- coding: utf-8 -*-
"""A~G 七种预处理变体（纯函数，输入 BGR，输出 BGR）。

约定：不改生产代码；A 即生产基线（原样），F/G 复用生产 red_clean/tight_crop 的语义。
第二阶段用同一 crop 分别跑 A~G，不叠加。
"""
import cv2
import numpy as np


def A_original(crop):
    """生产基线：原样返回。"""
    return crop


def B_clahe(crop):
    """灰度 + CLAHE 对比度增强，回 BGR。"""
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    return cv2.cvtColor(clahe, cv2.COLOR_GRAY2BGR)


def C_adaptive(crop):
    """自适应阈值二值化，回 BGR。"""
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                               cv2.THRESH_BINARY, 31, 10)
    return cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR)


def D_upscale(crop, h=96):
    """立方插值放大到高 h（不低于原高）。"""
    sc = max(1.0, float(h) / crop.shape[0])
    return cv2.resize(crop, None, fx=sc, fy=sc, interpolation=cv2.INTER_CUBIC)


def E_median(crop):
    """3x3 中值滤波去椒盐噪点。"""
    return cv2.medianBlur(crop, 3)


def F_red_clean(crop):
    """涂白红色印刷斜线（与生产 red_clean 同语义；不复制生产代码，这里按规则实现）。"""
    b, g, r = cv2.split(crop.astype(np.int16))
    red = (r - g > 18) & (r - b > 18)
    if red.mean() <= 0.002:
        return crop
    out = crop.copy()
    out[red] = 255
    return out


def G_tight(crop, pad=8, border=4):
    """按墨迹 bbox 紧裁；无实质笔画时回退原图（生产 tight_crop 返回 None 的情形）。"""
    if crop.size == 0:
        return crop
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    m = (g < 150).astype(np.uint8)
    m[:border, :] = 0
    m[-border:, :] = 0
    m[:, :border] = 0
    m[:, -border:] = 0
    ys, xs = np.where(m)
    if len(ys) < 25:
        return crop
    y0, y1 = max(0, ys.min() - pad), min(g.shape[0], ys.max() + pad + 1)
    x0, x1 = max(0, xs.min() - pad), min(g.shape[1], xs.max() + pad + 1)
    if y1 - y0 < 12 or x1 - x0 < 6:
        return crop
    return crop[y0:y1, x0:x1]


VARIANTS = {
    "A": A_original,
    "B": B_clahe,
    "C": C_adaptive,
    "D": D_upscale,
    "E": E_median,
    "F": F_red_clean,
    "G": G_tight,
}


def apply(name, crop):
    return VARIANTS[name](crop)


def _demo():
    rng = np.random.default_rng(0)
    crop = rng.integers(0, 255, (60, 120, 3), dtype=np.uint8)
    for name in "ABCDEFG":
        out = apply(name, crop)
        assert out.ndim == 3 and out.shape[2] == 3, name
    print("image_variants A~G OK")


if __name__ == "__main__":
    _demo()
