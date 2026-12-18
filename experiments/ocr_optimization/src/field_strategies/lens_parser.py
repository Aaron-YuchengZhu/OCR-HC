# -*- coding: utf-8 -*-
"""Step 4 —— 镜片种类结构化拆解（只读；生产 norm_lens 是纯字符串函数，调用安全）。

结构化 schema（item59_schema_proposal.md）：
  raw_text / refractive_index / material / base_curve / lens_type / diameter / parse_status

二次 norm_lens 守卫（防误纠）：仅当一次归一输出 == '1.60MR-8球模' 且原始 OCR 缺材料字
（MR/MR-8 等）时，才对输出再调一次 norm_lens 得到 '1.60MR-8球'。行21(原始'1.60')触发；
行11('1.60级8模P'输出'1.60MR-8球模Plus')不触发；行16('1.60v-8c60'输出含直径)不触发。

直径派生视图：仅当 lens_type 末尾两位 ∈ {60,65,70,75} 且前面已是合法品名时拆出；
raw_text 永远逐字保留。行12/行16 行号口径冲突（任务书 vs baseline）如实记录。

运行：venv python src/field_strategies/lens_parser.py
"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]      # experiments/ocr_optimization
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap              # noqa: E402
C = bootstrap()                                 # 把生产 scripts/ 与 src/ 入 sys.path
import abbr_map                                 # noqa: E402  生产纯字符串归一函数

# 行号口径冲突（item59_schema_proposal.md 第0节）：任务书举例行12，实测在成品行16
ROW_CALIBER_CONFLICT = {
    "task_book_row": 12, "baseline_row": 16,
    "note": "任务书『成品行12 1.60MR-8球60』实测在成品行16；差4；沿用 baseline.csv 口径并记录冲突",
}
DIAMETER_SET = ("60", "65", "70", "75")


def _has_material(text):
    t = str(text if text is not None else "").upper()
    return bool(re.search(r"MR|MR-?\d|CR-?\d|TRIVEX|PC", t))


def guarded_renorm(raw_ocr, first_result):
    """守卫式二次归一。返回 (候选值或 None, 理由)。不修改任何输入。"""
    first = first_result[0] if isinstance(first_result, tuple) else first_result
    if first is None:
        return None, "一次归一为空"
    if str(first).strip() != "1.60MR-8球模":
        return None, "一次归一输出≠1.60MR-8球模，不触发"
    if _has_material(raw_ocr):
        return None, "原始OCR含材料字，疑为真球模，不改"
    second, _ = abbr_map.norm_lens(first)
    if second and str(second).strip() == "1.60MR-8球":
        return "1.60MR-8球", "一次归一误补『模』且原文无材料字→二次归一去模"
    return None, "二次归一未得到预期品名"


def parse_diameter_view(lens_type):
    """从归一品名末尾拆直径派生视图。返回 (lens_type_kept, diameter, status)。"""
    s = str(lens_type if lens_type is not None else "").strip()
    m = re.search(r"(60|65|70|75)$", s)
    if not m or len(s) < 4:
        return s, "", "ok"
    prefix = s[:m.start()]
    # 仅当前缀已是合法品名（含折射率+材料）才拆；MR-8/UV400 的数字不在末尾两位集合
    if not _has_material(prefix) or not re.match(r"1\.\d\d", prefix):
        return s, "", "ok"
    return prefix, "￠" + m.group(1), "ok_with_diameter"


def parse_lens_structured(raw_ocr):
    """对原始 OCR 做结构化拆解；不改任何生产数据。"""
    raw = str(raw_ocr if raw_ocr is not None else "").strip()
    first = abbr_map.norm_lens(raw)
    lens_type = first[0] if isinstance(first, tuple) else first

    m_refr = re.search(r"1[.,]?\d{2}", raw.replace(" ", ""))
    refr = (m_refr.group(0).replace(",", ".") if m_refr else "")
    if refr and len(refr) == 3:            # 1.6 -> 1.60
        refr += "0"
    material = ""
    for mat in ("MR-10", "MR-8", "MR-7", "MR-9"):
        if mat.lower() in raw.lower().replace("-", "").replace(" ", ""):
            material = mat
            break
    face = ""
    if "非" in raw:
        face = "非球面"
    elif re.search(r"球|v-8|m2-8|m-8|级8模|8c", raw):
        face = "球面"
    if "模" in raw:
        face += "+模" if face else "模"

    renorm_candidate, renorm_reason = guarded_renorm(raw, first)
    kept, diameter, dia_status = parse_diameter_view(lens_type)

    status = "needs_review"
    if dia_status == "ok_with_diameter":
        status = "ok_with_diameter"
    elif first[1] if isinstance(first, tuple) else False:
        status = "ok"

    return {
        "raw_text": raw,
        "refractive_index": refr,
        "material": material,
        "base_curve": face,
        "lens_type": lens_type,
        "diameter": diameter,
        "lens_type_no_diameter": kept,
        "parse_status": status,
        "renorm_candidate": renorm_candidate,
        "renorm_reason": renorm_reason,
        "row_caliber_conflict": ROW_CALIBER_CONFLICT,
    }


def _demo():
    # 行21：'1.60' 一次归一误补『模』→ 守卫触发，候选 = 1.60MR-8球
    p21 = parse_lens_structured("1.60")
    assert p21["lens_type"] == "1.60MR-8球模", p21
    assert p21["renorm_candidate"] == "1.60MR-8球", p21
    assert p21["raw_text"] == "1.60"  # 原文保留

    # 行11：含材料字 + 输出带 Plus → 守卫不触发（防误纠）
    p11 = parse_lens_structured("1.60级8模P")
    assert p11["lens_type"] == "1.60MR-8球模Plus", p11
    assert p11["renorm_candidate"] is None and "≠" in p11["renorm_reason"], p11

    # 行16：'1.60v-8c60' → 直径派生 ￠60，raw_text 原样保留
    p16 = parse_lens_structured("1.60v-8c60")
    assert p16["lens_type"] == "1.60MR-8球60", p16
    assert p16["diameter"] == "￠60" and p16["lens_type_no_diameter"] == "1.60MR-8球", p16
    assert p16["parse_status"] == "ok_with_diameter"
    assert p16["raw_text"] == "1.60v-8c60"
    assert p16["row_caliber_conflict"]["baseline_row"] == 16

    # 行19：'1.6m球' 末尾无直径数字 → 不拆
    p19 = parse_lens_structured("1.6m球")
    assert p19["diameter"] == "" and p19["parse_status"] in ("ok", "needs_review"), p19

    # 脏数据：空值不崩
    pe = parse_lens_structured("")
    assert pe["raw_text"] == "" and pe["renorm_candidate"] is None

    print("lens_parser OK: row21 guarded renorm->1.60MR-8球; row11 not touched; row16 diameter ￠60 derived; raw_text preserved")


if __name__ == "__main__":
    __import__("sys").stdout.reconfigure(encoding="utf-8")
    _demo()
