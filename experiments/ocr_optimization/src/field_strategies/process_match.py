# -*- coding: utf-8 -*-
"""Step 5 —— 加工要求有限词典 + 短串吸附（只读策略）。

铁律（来自第二轮 field_strategy_comparison.csv + 业务表校准）：
  - 防雾膜(PEM 族) != 防滑膜(PSH/SH 族)，两个膜系族绝不互通；
  - 只把「整格就是短码」PEM/PSH/SH 吸附到 PEMI/PSHHT/SHHT（4 格，误纠=0）；
  - 带前缀/后缀修饰（防雾膜/防滑膜/蓝膜/特殊）的格子只产候选进复核，不自动改——
    修饰词位置与膜系族 OCR 都不可靠，自动改会误纠行6/8/12/14/15/19；
  - 已正确的长串（PSH-HT/SH-HT/HCT/PHC/EMI/特殊EMI）保持原值，不重写连字符。

方案：业务写法规范化依 norm_compare（去连字符/空格/小写），本模块只决定「是否改值」。

运行：venv python src/field_strategies/process_match.py
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap       # noqa: E402
C = bootstrap()
from src.business_truth import load_business_truth, norm_compare  # noqa: E402

# 有限词典：短码 -> (业务规范值, 膜系族)
SHORT_MAP = {
    "PEM": ("PEMI", "防雾膜"),
    "PSH": ("PSHHT", "防滑膜"),
    "SH": ("SHHT", "防滑膜"),
}
CANONICAL = {"PEMI", "PSHHT", "SHHT", "HCT", "PHC", "EMI", "特殊EMI"}
MODIFIERS = ("防雾膜", "防雾", "防滑膜", "防滑", "蓝膜", "蓝", "特殊")


def _core(text):
    """去连字符/空格并大写，用于短码判定。"""
    return norm_compare(text).upper().replace("-", "")


def _modifiers(text):
    """抽出 mods（可能多个），与去掉 mods 后的核心；按长词优先避免 蓝/蓝膜 重叠。"""
    s = str(text if text is not None else "")
    found = []
    rest = s
    for m in MODIFIERS:
        if m in rest:
            found.append(m)
            rest = rest.replace(m, "", 1)
    mods = []
    if any("防雾" in m for m in found):
        mods.append("防雾膜")
    if any("防滑" in m for m in found):
        mods.append("防滑膜")
    if any("蓝" in m for m in found):
        mods.append("蓝膜")
    if "特殊" in found:
        mods.append("特殊")
    return mods, rest.strip()


def family_of(value):
    """判定膜系族：防雾膜 / 防滑膜 / 通用。用于守卫，不做修改。"""
    s = str(value if value is not None else "")
    if "防雾" in s or "PEM" in norm_compare(s).upper():
        return "防雾膜"
    if "防滑" in s or "PSH" in norm_compare(s).upper() or norm_compare(s).upper() == "SH":
        return "防滑膜"
    return "通用"


def match_process(value, raw_ocr=None):
    """加工要求短串吸附。**绝不改修饰词/膜系族**。返回结构化 dict。"""
    raw = raw_ocr if raw_ocr is not None else value
    s = str(value if value is not None else "").strip()
    base_family = family_of(value)
    out = {
        "raw_ocr": raw, "base": value, "recommended": None, "candidates": [],
        "status": "no_change", "rationale": "", "needs_review": False,
        "family": base_family,
    }
    if not s:
        out["status"] = "unresolved"
        out["rationale"] = "空值"
        return out

    mods, core_raw = _modifiers(s)
    core = _core(core_raw)

    if core in SHORT_MAP:
        canon, fam = SHORT_MAP[core]
        # 膜系族守卫：短码自身族必须与修饰词族一致，否则不自动改（防误纠）
        mod_families = set(mods) & {"防雾膜", "防滑膜"}
        if mod_families and fam not in mod_families:
            out["status"] = "manual_review"
            out["needs_review"] = True
            out["rationale"] = "短码族(%s)与修饰词族(%s)冲突，不自动改" % (fam, "/".join(mods))
            return out
        if not mods:
            # 干净短码：自动采用；原文保留
            out["status"] = "corrected_candidate"
            out["recommended"] = canon
            out["candidates"] = [{"value": canon, "rule": "short_code_adsorb", "family": fam}]
            out["rationale"] = "整格短码 %s 唯一吸附 %s(%s族)" % (core, canon, fam)
            return out
        # 带修饰词：只产候选进复核，不改
        out["status"] = "manual_review"
        out["needs_review"] = True
        out["candidates"] = [{"value": canon, "rule": "short_code_with_modifier",
                              "modifiers": mods, "family": fam}]
        out["rationale"] = "短码+%s 只产候选；修饰词位置/族不自动改" % "/".join(mods)
        return out

    if core in CANONICAL or core.startswith("特殊"):
        out["status"] = "no_change"
        out["rationale"] = "已是业务规范写法，保持原值"
        return out

    out["status"] = "unresolved"
    out["rationale"] = "不在短码/规范词典内，保持原值"
    return out


def evaluate_process(reports=None):
    """对 17 行加工要求：命中率 + 新增 + 误纠率；误纠=0 才建议迁移。"""
    reports = reports or C["REPORTS"]
    import json
    data = json.load(open(reports / "baseline_records.json", encoding="utf-8"))
    recs = [r for r in data["records"] if r["field"] == "加工要求"]
    truth = load_business_truth(C["ROOT"] / "data" / "reference" / "golden" / "11月加硬生产记录表.xlsx")

    total = base_hit = strat_hit = new = false = 0
    rows = []
    for r in recs:
        row = r["成品行"]
        if row not in truth or "加工要求" not in truth[row]:
            continue
        t = truth[row]["加工要求"]
        base = r.get("final")
        m = match_process(base, raw_ocr=r.get("raw"))
        chosen = m["recommended"] if m["recommended"] is not None else base
        bh = norm_compare(base) == norm_compare(t)
        sh = norm_compare(chosen) == norm_compare(t)
        total += 1
        base_hit += int(bh)
        strat_hit += int(sh)
        if not bh and sh:
            new += 1
        if bh and not sh:
            false += 1
        rows.append({"row": row, "row_label": row, "base": base, "truth": t,
                     "status": m["status"], "recommended": m["recommended"],
                     "chosen": chosen, "base_hit": bh, "strategy_hit": sh,
                     "false_correction": (bh and not sh)})
    return {
        "total": total,
        "baseline_hits": base_hit,
        "strategy_hits": strat_hit,
        "baseline_accuracy": round(base_hit / total, 4) if total else 0.0,
        "strategy_accuracy": round(strat_hit / total, 4) if total else 0.0,
        "new_corrections": new,
        "false_corrections": false,
        "false_rate": round(false / total, 4) if total else 0.0,
        "recommend_migrate": (false == 0 and new > 0),
        "rows": rows,
    }


def _demo():
    # 短码吸附：干净短码 → 唯一采用
    assert match_process("PEM")["recommended"] == "PEMI"
    assert match_process("PSH")["recommended"] == "PSHHT"
    assert match_process("SH")["recommended"] == "SHHT"
    # 已正确长串：不动（连字符不重写）
    assert match_process("PSH-HT")["status"] == "no_change"
    assert match_process("SH-HT")["status"] == "no_change"
    assert match_process("HCT")["status"] == "no_change"
    assert match_process("特殊EMI")["status"] == "no_change"
    # 防雾膜 != 防滑膜：带修饰词只产候选、不自动改；族守卫
    r6 = match_process("防雾膜PSH-HT")     # 核心 PSHHT 已规范 → 保持，不重写连字符
    assert r6["status"] == "no_change" and r6["family"] == "防雾膜", r6
    r12 = match_process("蓝膜PSH")        # 短码+蓝膜 → 只产候选
    assert r12["status"] == "manual_review" and r12["recommended"] is None, r12
    r19 = match_process("蓝SH")
    assert r19["status"] == "manual_review" and r19["recommended"] is None, r19
    r_conf = match_process("防滑PEM")     # 防滑膜族 + PEM(防雾族短码) → 族冲突守卫
    assert r_conf["status"] == "manual_review" and r_conf["recommended"] is None, r_conf
    # 族不同：PEMI != PSHHT/SHHT，防雾膜 != 防滑膜
    assert family_of("PEMI") == "防雾膜" and family_of("PSHHT") == "防滑膜"
    assert family_of("防雾膜") == "防雾膜" and family_of("防滑膜") == "防滑膜"
    assert SHORT_MAP["PEM"][0] != SHORT_MAP["PSH"][0] != SHORT_MAP["SH"][0]

    rep = evaluate_process()
    assert rep["total"] == 17, rep
    assert rep["baseline_hits"] == 7, rep
    assert rep["strategy_hits"] == 11, rep
    assert rep["new_corrections"] == 4, rep
    assert rep["false_corrections"] == 0, rep
    assert rep["recommend_migrate"] is True
    print("process_match OK: 17 rows base 7/17 -> strategy 11/17, new=4, false=0, "
          "防雾膜/防滑膜 families kept distinct, migration recommended")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    _demo()
