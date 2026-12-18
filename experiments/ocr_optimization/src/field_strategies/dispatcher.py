# -*- coding: utf-8 -*-
"""Step 6 —— 统一状态分派器：串起四类策略，输出结构化结果。

状态枚举（统一口径）：
  exact_match          原文即业务规范写法，无需改（如 CI-148、PSH-HT）
  corrected_candidate  唯一候选自动采用（订单闭集唯一命中 / 加工短码 / 数量? 本轮不自动改数量）
  manual_review        多候选或族冲突，需人工复核
  unresolved           策略无结论（空值/格式外），保持原值
  no_change            策略判定不该动（占位词抑制 / 已规范 / 非目标字段）

输出：{field, row, raw_ocr, original, candidates, recommended, status, rationale, strategy}
**不修改任何输入**；数量字段本轮一律只产候选（recommended=None, manual_review）。

运行：venv python src/field_strategies/dispatcher.py
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap       # noqa: E402
C = bootstrap()
from src.field_strategies import order_match as om       # noqa: E402
from src.field_strategies import lens_parser as lp       # noqa: E402
from src.field_strategies import process_match as pm     # noqa: E402
from src.field_strategies import quantity_inference as qi  # noqa: E402

STATUSES = ("exact_match", "corrected_candidate", "manual_review", "unresolved", "no_change")
NUMERIC_FIELDS = ("新片投产", "返工投产", "旋涂", "打底", "加硬合格", "垃圾点",
                  "加硬报废", "返工退膜", "留片", "送一部事检不良")


def _base(raw_ocr, value):
    return raw_ocr if raw_ocr is not None else value


def dispatch_cell(field, value, raw_ocr=None, views=None, reference_values=None,
                  order_closed_set=None, lens_first=None):
    """对单格分派策略。返回统一结构化 dict（所有字段都不改输入）。"""
    raw = _base(raw_ocr, value)
    out = {
        "field": field, "raw_ocr": raw, "original": value,
        "candidates": [], "recommended": None,
        "status": "unresolved", "rationale": "", "strategy": None,
    }

    if field == "订单编号":
        r = om.match_order(value, raw_ocr=raw, closed_set=order_closed_set)
        out.update(candidates=r["candidates"], recommended=r["recommended"],
                   rationale=r["rationale"], strategy="order_match")
        # 精确命中闭集（编辑距离0）→ exact_match；否则 unique → corrected_candidate
        if r["status"] == "corrected_candidate":
            d = r["candidates"][0].get("edit_distance", 1) if r["candidates"] else 1
            out["status"] = "exact_match" if d == 0 else "corrected_candidate"
        else:
            out["status"] = {"no_change": "no_change", "manual_review": "manual_review",
                             "unresolved": "unresolved"}[r["status"]]

    elif field == "镜片种类":
        first = lens_first if lens_first is not None else (raw, False)
        p = lp.parse_lens_structured(raw)
        cand = []
        if p["renorm_candidate"]:
            cand.append({"value": p["renorm_candidate"], "rule": "guarded_renorm",
                         "rationale": p["renorm_reason"]})
        if p["diameter"]:
            cand.append({"value": p["diameter"], "rule": "diameter_view",
                         "rationale": "末尾数字拆直径派生视图（raw_text 保留）"})
        out.update(candidates=cand, strategy="lens_parser",
                   rationale=p["renorm_reason"])
        # 镜片本轮不自动改生产值（守卫候选只进复核）
        out["status"] = "manual_review" if cand else (
            "exact_match" if p["parse_status"] in ("ok", "ok_with_diameter") else "no_change")

    elif field == "加工要求":
        r = pm.match_process(value, raw_ocr=raw)
        out.update(candidates=r["candidates"], recommended=r["recommended"],
                   rationale=r["rationale"], strategy="process_match")
        out["status"] = {"corrected_candidate": "corrected_candidate",
                         "manual_review": "manual_review",
                         "no_change": "no_change", "unresolved": "unresolved"}[r["status"]]

    elif field in NUMERIC_FIELDS:
        r = qi.infer_quantity(value, raw_ocr=raw, views=views,
                              reference_values=reference_values)
        out.update(candidates=r["candidates"], strategy="quantity_inference",
                   rationale="数量只产候选 + 标复核，不覆盖原值" if r["candidates"] else "无候选")
        out["status"] = "manual_review" if r["candidates"] else "no_change"

    else:
        out["status"] = "no_change"
        out["rationale"] = "非策略目标字段（备注等），保持原值"

    assert out["status"] in STATUSES, out
    return out


def _demo():
    # 订单：唯一命中自动采用；占位词 no_change；精确命中 exact_match
    r11 = dispatch_cell("订单编号", "J0P2611039", raw_ocr="J0P2611039")
    assert r11["status"] == "corrected_candidate" and r11["recommended"] == "JOP2611039", r11
    r13 = dispatch_cell("订单编号", "CI-148", raw_ocr="CI-148")
    assert r13["status"] == "exact_match", r13
    r5 = dispatch_cell("订单编号", "订单号", raw_ocr="订单要")
    assert r5["status"] == "no_change" and r5["recommended"] is None, r5

    # 镜片：行21 守卫候选进复核（不自动改）；行11 已规范 exact_match
    r21 = dispatch_cell("镜片种类", "1.60MR-8球模", raw_ocr="1.60")
    assert r21["status"] == "manual_review" and r21["candidates"][0]["value"] == "1.60MR-8球", r21
    r11l = dispatch_cell("镜片种类", "1.60MR-8球模Plus", raw_ocr="1.60级8模P")
    assert r11l["status"] == "exact_match", r11l

    # 加工：短码自动采用；带膜系修饰进复核
    r7 = dispatch_cell("加工要求", "PEM", raw_ocr="Ptm")
    assert r7["status"] == "corrected_candidate" and r7["recommended"] == "PEMI", r7
    r6 = dispatch_cell("加工要求", "防雾膜PSH-HT", raw_ocr="防细胜Psu-H7")
    assert r6["status"] == "no_change", r6

    # 数量：只产候选 + manual_review，recommended 恒 None
    v6 = {"view_0": "7005", "view_1": "7005", "view_2": "27005",
          "tight_view_0": "7OD5", "tight_view_1": "7OD5", "tight_view_2": "7005"}
    rq = dispatch_cell("新片投产", 7005.0, raw_ocr="7005", views=v6,
                       reference_values=[82, 16.5, 6, 47.5])
    assert rq["status"] == "manual_review" and rq["recommended"] is None, rq
    assert any(c["value"] == 70.5 for c in rq["candidates"]), rq

    # 其他字段：no_change
    ro = dispatch_cell("备注", "x", raw_ocr="x")
    assert ro["status"] == "no_change"

    # 所有输出都含统一键
    for r in (r11, r21, r7, rq, ro):
        assert set(r) >= {"field", "raw_ocr", "original", "candidates",
                          "recommended", "status", "rationale", "strategy"}
        assert r["original"] is not None or r["field"] == "备注"

    print("dispatcher OK: 5 statuses unified; order/lens/process/quantity chained; "
          "no input mutated; quantity never auto-adopted")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    _demo()
