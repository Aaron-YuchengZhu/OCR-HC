# -*- coding: utf-8 -*-
"""从 data/reference/golden/11月加硬生产记录表.xlsx 的 sheet27（11/27 夜班 E 组块）读业务真值。

分阶段一核对：`norm` 的分母真值必须取自这里，而不是 golden.json 自己
（否则只是对它自己做去连字符，等于没做第二套指标）。

sheet27 结构（已核实）：
- A1 = '11 月 27 日 加硬生产记录表'
- 表头 row3（班组/订单编号/镜片种类/加工要求/投产/加硬合格/...）+ row4（新片投产/返工投产/.../旋涂/打底/防雾）
- E 组块数据 row129..145（17 行），成品行 5..21 -> row = 成品行 + 124
- '合计' 在 row158

字段 -> 列映射（= 生产 COLS 在业务表的落位）：
  订单编号=B 镜片种类=C 加工要求=E 新片投产=F 返工投产=G 旋涂=J 打底=K
  加硬合格=M 垃圾点=O 加硬报废=Q 返工退膜=R 留片=S 送一部事检不良=T
"""
import re
from pathlib import Path

from openpyxl import load_workbook

from owner_truth import OWNER_LENS_TRUTH

SHEET = "27"
ROW_START, ROW_END = 129, 145        # E 组块 17 行
FIELD_COL = {
    "订单编号": "B", "镜片种类": "C", "加工要求": "E",
    "新片投产": "F", "返工投产": "G", "旋涂": "J", "打底": "K",
    "加硬合格": "M", "垃圾点": "O", "加硬报废": "Q", "返工退膜": "R",
    "留片": "S", "送一部事检不良": "T",
}
TEXT_FIELDS = ("订单编号", "镜片种类", "加工要求")


def norm_compare(s):
    """只做 去连字符 + 去空格 + 大小写归一；不 NFKC、不做语义替换。"""
    return re.sub(r"[-\s]", "", str(s if s is not None else "")).lower()


def load_business_truth(xlsx_path, apply_owner_overlay=True):
    """返回 {成品行: {字段: 业务真值}}；业务表该格为空则不写该键。

    apply_owner_overlay=False 时返回未覆盖的原始 sheet27（用于统计 golden.json
    与业务表原始文本的不一致度）。
    """
    wb = load_workbook(xlsx_path, data_only=True, read_only=True)
    ws = wb[SHEET]
    truth = {}
    for row in range(ROW_START, ROW_END + 1):
        成品行 = row - 124
        rec = {}
        for field, col in FIELD_COL.items():
            v = ws["%s%d" % (col, row)].value
            if v is not None and str(v).strip() != "":
                rec[field] = v
        # owner 2026-12-14 逐行标注覆盖「镜片种类」，优先级最高（业务表为准）。
        if apply_owner_overlay and 成品行 in OWNER_LENS_TRUTH:
            rec["镜片种类"] = OWNER_LENS_TRUTH[成品行]
        truth[成品行] = rec
    wb.close()
    return truth


def business_hit(value, truth, field):
    """norm 命中：文本走归一，数字 |差|<0.01；truth 为空返回 None（不计分母）。"""
    if field not in truth:
        return None
    t = truth[field]
    if field not in TEXT_FIELDS:
        try:
            return value is not None and abs(float(value) - float(t)) < 0.01
        except (TypeError, ValueError):
            return False
    return norm_compare(value) == norm_compare(t)


def _demo():
    # 用实际 sheet27 几个已知格自检映射
    here = Path(__file__).resolve().parents[3]          # OCR-HC
    t = load_business_truth(here / "data" / "reference" / "golden" / "11月加硬生产记录表.xlsx")
    assert len(t) == 17 and 5 in t and 21 in t
    assert t[5]["订单编号"] == "订单要"
    # owner 逐行标注覆盖生效（按序号 i -> 成品行 i+4）
    assert t[10]["镜片种类"] == "1.67MR-7非UV400"        # 原 sheet27 为 1.67MR-7非UV406
    assert t[16]["镜片种类"] == "1.60MR-8球60"           # 原 sheet27 无「60」结尾
    assert t[6]["镜片种类"] == "1.67MR-10非UV"           # 原 sheet27 为 1.67MR-10非UV++
    assert t[6]["新片投产"] == 70.5                      # 行6(=row130) 真值 70.5，golden.json 记 7005
    assert t[11]["订单编号"] == "JOP2611039"             # 行11(=row135)
    assert t[12]["订单编号"] == "EW-480"                 # 行12(=row136)
    assert t[20]["订单编号"] == "OPT-599"                # 行20(=row144)：golden.json 记 OPT-595
    assert business_hit("70.5", t[6], "新片投产") is True
    assert business_hit("7005", t[6], "新片投产") is False
    assert business_hit("JOP2611039", t[11], "订单编号") is True
    print("business_truth OK: sheet27 rows 129-145 -> 成品行 5-21, 17 rows; owner 17-row lens overlay applied")


if __name__ == "__main__":
    _demo()
