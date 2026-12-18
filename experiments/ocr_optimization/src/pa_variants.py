# -*- coding: utf-8 -*-
"""PA 第二轮指定的六法预处理 B~G（纯函数，BGR 入 -> BGR 出）。

命名对照（与首轮 image_variants.py 的既有函数一一说明，既有函数不改动）：
  PA_B CLAHE          ↔ image_variants.B_clahe（同源：灰度 CLAHE 后回 BGR）
  PA_C 轻度去噪        ↔ image_variants.E_median 近似（这里用双边滤波，边缘保留、更轻）
  PA_D 形态学增强      ↔ 无既有对应（新增）
  PA_E 2 倍放大        ↔ image_variants.D_upscale 近似（那个按高度补到 96，这里固定 2x）
  PA_F 3 倍放大        ↔ 无既有对应（新增）
  PA_G 去表格线        ↔ 无既有对应（新增；与 F_red_clean 去红斜线不同）

首轮既有 C_adaptive/F_red_clean/G_tight 不在 PA 六法内，仅在对照表里标注。
六法彼此独立、不叠加。
"""
import cv2
import numpy as np


def PA_B_clahe(crop):
    """B.CLAHE：灰度直方图均衡（限制对比度），回 BGR。"""
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    return cv2.cvtColor(clahe, cv2.COLOR_GRAY2BGR)


def PA_C_mild_denoise(crop):
    """C.轻度去噪：双边滤波，去椒盐但保留笔画边缘（比 3x3 中值更轻）。"""
    return cv2.bilateralFilter(crop, d=5, sigmaColor=40, sigmaSpace=40)


def PA_D_morpho(crop):
    """D.形态学增强：小半径闭运算补断墨 + 开运算去孤立噪点。"""
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    out = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, k)
    out = cv2.morphologyEx(out, cv2.MORPH_OPEN, k)
    return cv2.cvtColor(out, cv2.COLOR_GRAY2BGR)


def PA_E_up2x(crop):
    """E.2 倍放大：立方插值 2x。"""
    return cv2.resize(crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)


def PA_F_up3x(crop):
    """F.3 倍放大：立方插值 3x。"""
    return cv2.resize(crop, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)


def PA_G_degrid(crop):
    """G.去表格线：形态学检测长横/竖线后按位与抹除，只留墨迹。"""
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    # 长结构元只提直线；笔迹短，不会被整段提起
    kh = max(9, w // 8)
    kv = max(9, h // 8)
    horiz = cv2.morphologyEx(gray, cv2.MORPH_OPEN,
                             cv2.getStructuringElement(cv2.MORPH_RECT, (kh, 1)))
    vert = cv2.morphologyEx(gray, cv2.MORPH_OPEN,
                            cv2.getStructuringElement(cv2.MORPH_RECT, (1, kv)))
    lines = cv2.bitwise_or(horiz, vert)
    clean = cv2.bitwise_and(gray, gray, mask=cv2.bitwise_not(lines))
    return cv2.cvtColor(clean, cv2.COLOR_GRAY2BGR)


PA_VARIANTS = {
    "PA_B": PA_B_clahe,
    "PA_C": PA_C_mild_denoise,
    "PA_D": PA_D_morpho,
    "PA_E": PA_E_up2x,
    "PA_F": PA_F_up3x,
    "PA_G": PA_G_degrid,
}

# 显式映射：PA 方案 ↔ 首轮 image_variants 既有命名（首轮函数保持不动）
PA_TO_ROUND1 = {
    "PA_B": ("B.CLAHE", "B_clahe", "同源，同参数"),
    "PA_C": ("C.轻度去噪", "E_median", "近似：双边滤波替代 3x3 中值，更轻、保边"),
    "PA_D": ("D.形态学增强", "—", "新增，首轮无对应"),
    "PA_E": ("E.2倍放大", "D_upscale", "近似：固定 2x vs 补高到 96px"),
    "PA_F": ("F.3倍放大", "—", "新增，首轮无对应"),
    "PA_G": ("G.去表格线", "—", "新增，首轮无对应（F_red_clean 去的是红斜线，不同）"),
}


def apply(name, crop):
    return PA_VARIANTS[name](crop)


def _demo():
    rng = np.random.default_rng(0)
    crop = rng.integers(0, 255, (60, 120, 3), dtype=np.uint8)
    for name in PA_VARIANTS:
        out = apply(name, crop)
        assert out.ndim == 3 and out.shape[2] == 3, name
    # 放大倍数可验证
    assert apply("PA_E", crop).shape[:2] == (120, 240)
    assert apply("PA_F", crop).shape[:2] == (180, 360)
    print("pa_variants PA_B..PA_G OK; round1 mapping:",
          {k: v[1] for k, v in PA_TO_ROUND1.items()})


if __name__ == "__main__":
    _demo()
