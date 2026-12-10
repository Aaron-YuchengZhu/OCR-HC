# -*- coding: utf-8 -*-
"""Golden 回归测试 + 全表规范化效果统计。

Golden 来源：用户 2026-12-09 在 生产记录表1127夜班.xlsx 行30-46 亲手标注，
逐字记录于对话摘要 b4。文本列 17 行、数字列 5 处修正均来自该标注，非 OCR 生成。
"""
import sys, json, glob
sys.stdout.reconfigure(encoding="utf-8")
import abbr_map as am
from openpyxl import load_workbook

# ---------- Golden：用户逐字标注 ----------
# (订单, 镜片, 加工) 17 行
GOLD_TEXT = [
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
# 数字列 5 处修正：成品行号 -> {列号(1-based): 正确值}；None=原表为空
GOLD_NUM = {
    7:  {4: 163.5},   # 新片投产 OCR 读成 16.5
    11: {5: None},    # 返工投产 OCR 多读一个 3
    16: {10: None},   # 加硬报废
    17: {9: None, 10: None},  # 垃圾点、加硬报废
}
# 表头：用户手写核对
GOLD_HEADER = {"A2": "班组：E", "C2": "班次：夜", "E2": "记录人：邵洪强", "G2": "日期：11.27"}


def golden_check():
    ws = load_workbook("output/加硬生产记录表/生产记录表1127夜班.xlsx").active
    ok = []
    # 文本列
    for i, (go, gl, gr) in enumerate(GOLD_TEXT):
        r = i + 5
        got = (ws.cell(r, 1).value, ws.cell(r, 2).value, ws.cell(r, 3).value)
        exp = (go, gl, gr)
        for name, a, b in zip(("订单", "镜片", "加工"), got, exp):
            ok.append((str(a) == str(b), "行%d %s: 得[%s] 期[%s]" % (r, name, a, b)))
    # 数字列
    for r, cols in GOLD_NUM.items():
        for c, exp in cols.items():
            got = ws.cell(r, c).value
            good = (got is None and exp is None) or (
                got is not None and exp is not None and abs(float(got) - float(exp)) < 0.01)
            ok.append((good, "行%d 列%d: 得[%s] 期[%s]" % (r, c, got, exp)))
    # 表头
    for addr, exp in GOLD_HEADER.items():
        got = ws[addr].value
        ok.append((str(got) == exp, "表头 %s: 得[%s] 期[%s]" % (addr, got, exp)))
    passed = sum(1 for good, _ in ok if good)
    print("=== Golden 回归（1127夜班）: %d/%d 通过 ===" % (passed, len(ok)))
    for good, msg in ok:
        if not good:
            print("  ✗", msg)
    return passed, len(ok)


def norm_stats():
    """统计规范化器在全部表格文本列上的改变量与去向。"""
    d = json.load(open("all_data.json", encoding="utf-8"))
    changed = same = 0
    changed_conf = 0   # 规范化后有闭集依据的
    changed_garbage = 0  # 规范化前后都是垃圾/未识别
    samples = []
    for grp in ("hard", "daily"):
        for sheet in d[grp]:
            for row in sheet.get("rows", []):
                cells = row["cells"]
                for key, fn in (("订单编号", am.norm_order),
                                ("镜片种类", lambda x: am.norm_lens(x)[0]),
                                ("加工要求", lambda x: am.norm_requirement(x)[0])):
                    raw = (cells.get(key) or {}).get("text")
                    if not raw:
                        continue
                    new = fn(raw)
                    if new and str(new) != str(raw):
                        changed += 1
                        if key == "镜片种类" and am.norm_lens(raw)[1]:
                            changed_conf += 1
                        elif key == "加工要求" and am.norm_requirement(raw)[1]:
                            changed_conf += 1
                        elif key == "订单编号":
                            changed_conf += 1
                        else:
                            changed_garbage += 1
                        if len(samples) < 8:
                            samples.append((grp, key, raw, new))
                    else:
                        same += 1
    print("\n=== 全表规范化效果 ===")
    print("文本格总数(非空): %d" % (changed + same))
    print("被规范化改变: %d (有闭集依据 %d / 仍存疑 %d)" %
          (changed, changed_conf, changed_garbage))
    print("原样保留: %d" % same)
    print("样例:")
    for grp, key, raw, new in samples:
        print("  [%s] %s: %r -> %r" % (grp, key, raw, new))


if __name__ == "__main__":
    golden_check()
    norm_stats()
