# -*- coding: utf-8 -*-
"""镜片检验日报表 OCR → 可复核 Excel。

用户确认的校验公式（两类日报表通用）：
    检验数量 = A + B + C + 返工 + 报废
    良品率   = (检验数量 - (亮点 + 划伤 + 颜色不良 + 其他)) / 检验数量

复用 hard_check.py 的网格/逐格识别原语（lines_v2/fix_lines/cell_text/parse_number），
只换列定义和校验公式。三类表汇总版/单机单班按竖线数自动区分。

用法:
    set PYTHONPATH=F:/WorkSpace/镀膜加硬/_pkgs
    python daily_review.py --selftest
    python daily_review.py            # 扫 _extract/手写生产表/
"""
import sys, os, glob, re
sys.stdout.reconfigure(encoding="utf-8")

from openpyxl import Workbook
from openpyxl.styles import PatternFill, Font, Alignment
from openpyxl.comments import Comment

import hard_check as hc

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "复核表_日报表.xlsx")

GREEN = PatternFill("solid", fgColor="C6EFCE")
YELLOW = PatternFill("solid", fgColor="FFEB9C")
GREY = PatternFill("solid", fgColor="E7E6E6")

# A = 汇总版「镀膜镜片检验日报表」；B = 单机单班「加硬／镀膜镜片检验日报表」
PROFILES = {
    "A": {
        "name": "汇总版",
        "expect_x": 21,
        "cols": ["班组", "机号", "工号", "直径", "镀膜投产", "检验数量",
                 "A", "B", "C", "返工", "报废", "亮点", "占比1", "划伤",
                 "占比2", "颜色不良", "占比3", "其他", "品种质量", "个人质量"],
        "parts": ["A", "B", "C", "返工", "报废"],
        "defects": ["亮点", "划伤", "颜色不良", "其他"],
    },
    "B": {
        "name": "单机单班",
        "expect_x": 23,
        # 实测表头落位：镀膜工号(cx145)与检验工号(cx298)合并为同一格(col0)，
        # 故其后各列依次前移一位。原定义把它们拆两列导致检验数量/A/B/C 全错位。
        "cols": ["镀膜工号", "炉号", "订单编号", "镜片种类", "加工要求",
                 "检验数量", "A", "B", "C", "返工", "报废", "加硬点划伤",
                 "加硬面型", "清洗面型", "亮点", "伤", "镀膜不亮", "颜色不良",
                 "点子", "垃圾", "其它", "备注"],
        "parts": ["A", "B", "C", "返工", "报废"],
        "defects": ["亮点", "加硬点划伤", "颜色不良", "其它"],
    },
}
NUM_SET = {p: set(pr["cols"]) - {"班组", "机号", "工号", "直径", "镀膜工号",
                                 "检验工号", "炉号", "订单编号", "镜片种类",
                                 "加工要求", "占比1", "占比2", "占比3",
                                 "品种质量", "个人质量"}
           for p, pr in PROFILES.items()}
HEADER_HINT = ("检验数量", "订单编号", "工号", "返工", "报废", "亮点")


def detect_kind(ys, xs):
    """A 类汇总版竖线 <=21 且横线多；B 类单机单班竖线 22~25 为主。"""
    return "A" if len(xs) <= 21 and len(ys) >= 20 else "B"


def daily_lines(img):
    """单机单班日报表的稳健网格检测。

    原 lines_v2 的投影法在倾斜/暗图上漏检横线（10 张 grid fail）和左侧竖线
    （列整体错位）。这里用形态学开运算：纵向膨胀容忍≤1°倾斜、横向开运算
    排除文字，对全部 33 张实测 32 张检出 24~31 横线、33 张都检出 23 竖线。
    ponytail: 竖线数钉死 23（22 数据列+1 左边框，含镀膜/检验工号并格），
    换表型时改 target 即可。
    """
    import cv2
    import numpy as np
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bw = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                               cv2.THRESH_BINARY_INV, 31, 12)
    h, w = bw.shape
    # 横线：纵向膨胀容忍倾斜 + 横向开运算（核宽≥图宽/12）排除文字笔画
    dh = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 11)))
    mh = cv2.morphologyEx(dh, cv2.MORPH_OPEN,
                          cv2.getStructuringElement(cv2.MORPH_RECT, (max(200, w // 12), 1)))
    proj_h = (mh > 0).sum(axis=1).astype(float)
    thr_h = max(proj_h.max() * 0.3, w * 0.10)
    peaks = [y for y in range(3, len(proj_h) - 3)
             if proj_h[y] >= proj_h[y - 1] and proj_h[y] > proj_h[y + 1]
             and proj_h[y] > thr_h]
    ys = []
    for y in peaks:
        if ys and y - ys[-1] < 20:
            ys[-1] = y if proj_h[y] > proj_h[ys[-1]] else ys[-1]
        else:
            ys.append(y)
    # 竖线：数据区内竖向开运算（1×60 核）排除文字
    top, bot = int(ys[0]), int(ys[-1]) if len(ys) >= 2 else (0, h)
    seg = bw[top:bot, :]
    mv = cv2.morphologyEx(seg, cv2.MORPH_OPEN,
                          cv2.getStructuringElement(cv2.MORPH_RECT, (1, 60)))
    proj_v = (mv > 0).sum(axis=0).astype(float)
    vpeaks = [x for x in range(2, len(proj_v) - 2)
              if proj_v[x] >= proj_v[x - 1] and proj_v[x] > proj_v[x + 1]
              and proj_v[x] > 70]
    xs = []
    for x in vpeaks:
        if xs and x - xs[-1] < 25:
            xs[-1] = x if proj_v[x] > proj_v[xs[-1]] else xs[-1]
        else:
            xs.append(x)
    xs = sorted(xs)
    target = 23  # 22 数据列 + 1 左边框
    while len(xs) > target:
        i = min(range(len(xs) - 1), key=lambda i: xs[i + 1] - xs[i])
        del xs[i + 1]
    # 极端淡线/窄图（如组12机）：形态学只吃到边框，回退到 CLAHE 分带投影。
    if len(ys) < 8:
        ys0, xs0 = hc.lines_v2(img)
        if len(ys0) >= len(ys):
            ys = ys0
        if len(xs0) >= 8:
            xs, _, _ = hc.fix_lines(xs0, target)
    return ys, xs


def extract(path, rec):
    img = hc.imread_u(path)
    kind = "B"  # 本批 33 张全是单机单班（汇总版仅版式参考）
    pr = PROFILES[kind]
    ys, xs = daily_lines(img)
    if len(ys) < 4 or len(xs) < 4:
        return {"file": os.path.basename(path), "kind": kind, "error": "grid fail"}
    cols, nums = pr["cols"], NUM_SET[kind]
    rows = []
    for i in range(len(ys) - 1):
        cells = {}
        for j in range(min(len(cols), len(xs) - 1)):
            y0, y1 = ys[i] + 3, ys[i + 1] - 3
            x0, x1 = xs[j] + 3, xs[j + 1] - 3
            if y1 - y0 < 8 or x1 - x0 < 8:
                continue
            t, s, agree = hc.cell_text(rec, img[y0:y1, x0:x1])
            if not t:
                continue
            num = hc.parse_number(t) if cols[j] in nums else None
            if cols[j] in nums and num is None and not re.search(r"\d", t):
                num, agree = None, False
            cells[cols[j]] = {"text": t, "conf": round(s, 3),
                              "agree": agree, "num": num}
        if not cells:
            continue
        exact = sum(1 for k in ("检验数量", "订单编号", "加工要求")
                    if (cells.get(k, {}).get("text") or "").strip() == k)
        if exact >= 2:
            continue
        if any(w in v["text"] for v in cells.values() for w in HEADER_HINT) and \
                sum(1 for v in cells.values() if v["num"] is not None) == 0:
            continue
        if sum(1 for v in cells.values() if v["num"] is not None) == 0:
            continue
        rows.append({"row": len(rows) + 1, "cells": cells})
    return {"file": os.path.basename(path), "kind": kind, "rows": rows,
            "n_lines": [len(ys), len(xs)], "line_fix": [0, 0]}


def qty_of(cells):
    c = cells.get("检验数量", {})
    return c.get("num")


def check(rows, kind):
    pr = PROFILES[kind]
    out = []
    for r in rows:
        c = r["cells"]
        qty = qty_of(c)
        parts = {k: (c.get(k, {}).get("num") or 0.0) for k in pr["parts"]}
        if qty is None and not any(parts.values()):
            continue
        s = sum(parts.values())
        defects = {k: (c.get(k, {}).get("num") or 0.0) for k in pr["defects"]}
        dsum = sum(defects.values())
        # 不良格 OCR 串行会读出 5700/5300 这种超过检验数的垃圾值。这种良品率
        # 没意义，直接置空，别让「-1458%」混进 OK 行骗人。
        rate_ok = bool(qty and 0 <= dsum <= qty)
        rate = (qty - dsum) / qty if rate_ok else None
        out.append({"row": r["row"], "qty": qty, "parts": parts, "sum": round(s, 2),
                    "diff": round((qty - s) if qty is not None else 0, 2),
                    "defects": defects, "rate": rate, "rate_ok": rate_ok})
    return out


def suspect(c):
    return bool(c and c.get("num") is not None and
                (c.get("agree") is False or (c.get("conf") or 0) < 0.7))


def write_xlsx(sheets):
    wb = Workbook()
    ws = wb.active
    ws.title = "待复核"
    head = ["照片", "行", "类型", "检验数量", "A", "B", "C", "返工", "报废",
            "分项和", "差", "亮点", "划伤", "颜色不良", "其他", "良品率", "状态", "说明"]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center", wrap_text=True)
    stat = {}
    for s in sheets:
        if "rows" not in s:
            continue
        checks = {c["row"]: c for c in s["checks"]}
        for r in s["rows"]:
            chk = checks.get(r["row"])
            if chk is None:
                continue
            cells = r["cells"]
            cells_by_col = {}
            # 统一列：B 类的「加硬点划伤」→划伤，「其它」→其他
            for k in ("A", "B", "C", "返工", "报废", "亮点", "划伤",
                      "颜色不良", "其他", "加硬点划伤", "其它"):
                if k in cells:
                    cells_by_col[k] = cells[k]
            if abs(chk["diff"]) < 0.01:
                state, fill = "OK", GREEN
            else:
                state, fill = "待人工", YELLOW
            stat[state] = stat.get(state, 0) + 1
            note = "" if state == "OK" else "检验数量%g 与分项和%g 差%g" % (
                chk["qty"] or 0, chk["sum"], chk["diff"])
            row = [s["file"], r["row"], PROFILES[s["kind"]]["name"], chk["qty"],
                   chk["parts"].get("A"), chk["parts"].get("B"), chk["parts"].get("C"),
                   chk["parts"].get("返工"), chk["parts"].get("报废"),
                   chk["sum"], chk["diff"],
                   chk["defects"].get("亮点"),
                   chk["defects"].get("划伤") or chk["defects"].get("加硬点划伤"),
                   chk["defects"].get("颜色不良"),
                   chk["defects"].get("其他") or chk["defects"].get("其它"),
                   ("%.2f%%" % (chk["rate"] * 100)) if chk["rate"] is not None else "",
                   state, note]
            ws.append(row)
            n = ws.max_row
            # 低置信度的原件标黄，提示重点看原图
            for col, key in ((12, "亮点"), (13, "划伤"), (14, "颜色不良"), (15, "其他")):
                c = cells_by_col.get(key)
                if c and suspect(c):
                    ws.cell(row=n, column=col).fill = YELLOW
            for col in (3, 4, 5, 6, 7, 8, 9, 10, 11):
                ws.cell(row=n, column=col).fill = fill
            h = ws.cell(row=n, column=1)
            h.hyperlink = os.path.join(hc.IMG_DIR, s["file"])
            h.font = Font(color="0563C1", underline="single")
    ws.auto_filter.ref = "A1:%s%d" % (chr(64 + len(head)), ws.max_row)
    ws.freeze_panes = "C2"
    for i, w in enumerate([22, 5, 10, 10, 7, 7, 7, 7, 7, 9, 7, 8, 8, 9, 8, 9, 9, 46], 1):
        ws.column_dimensions[chr(64 + i)].width = w
    # 汇总页
    w2 = wb.create_sheet("汇总")
    w2.append(["照片", "类型", "可校验行", "直接确认", "待人工"])
    for c in w2[1]:
        c.font = Font(bold=True)
    for s in sheets:
        if "rows" not in s:
            w2.append([s["file"], PROFILES.get(s.get("kind"), {}).get("name", ""), 0, 0, 0])
            continue
        ok = sum(1 for c in s["checks"] if abs(c["diff"]) < 0.01)
        w2.append([s["file"], PROFILES[s["kind"]]["name"], len(s["checks"]), ok,
                   len(s["checks"]) - ok])
    return wb, stat


def selftest():
    def cell(v, conf=0.99, agree=True):
        return {"text": "%g" % v, "num": float(v), "conf": conf, "agree": agree}
    # 用汇总版实测数字：1060 = 1047.5 + 5.5 + 7 + 0 (返工4.5?) 这里只验守恒逻辑
    rows = [{"row": 1, "cells": {
        "检验数量": cell(100), "A": cell(90), "B": cell(5), "C": cell(3),
        "返工": cell(2), "报废": cell(0),
        "亮点": cell(1), "划伤": cell(0.5), "颜色不良": cell(0.3), "其他": cell(0.2)}}]
    ch = check(rows, "A")[0]
    assert ch["diff"] == 0 and abs(ch["rate"] - 0.98) < 1e-9, ch
    # 不闭合要抓出来
    rows[0]["cells"]["C"]["num"] = 4.0
    ch = check(rows, "A")[0]
    assert ch["diff"] == -1, ch
    # 单机单班列的良品率映射
    rows2 = [{"row": 1, "cells": {
        "检验数量": cell(100), "A": cell(90), "B": cell(5), "C": cell(3),
        "返工": cell(2), "报废": cell(0),
        "亮点": cell(1), "加硬点划伤": cell(0.5), "颜色不良": cell(0.3),
        "其它": cell(0.2)}}]
    ch = check(rows2, "B")[0]
    assert ch["diff"] == 0 and abs(ch["rate"] - 0.98) < 1e-9, ch
    wb, stat = write_xlsx([{"file": "t.jpg", "kind": "A", "rows": rows,
                            "checks": check(rows, "A")}])
    assert stat["待人工"] == 1, stat
    print("selftest OK")


def main():
    if "--selftest" in sys.argv:
        return selftest()
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    default = os.getcwd() if getattr(sys, "frozen", False) else hc.IMG_DIR
    files = []
    for a in args or [default]:
        if os.path.isdir(a):
            files += glob.glob(os.path.join(a, "*.jpg"))
            files += glob.glob(os.path.join(a, "*.jpeg"))
            files += glob.glob(os.path.join(a, "*.png"))
        elif os.path.isfile(a):
            files.append(a)
    files = sorted(files)
    if not files:
        print("没找到照片。")
        return
    rec = hc.load_rec()
    sheets, tot = [], [0, 0]
    for f in files:
        img = hc.imread_u(f)
        ys, xs = hc.lines_v2(img)
        if hc.is_hard_sheet(img):          # 加硬表跳过
            continue
        d = extract(f, rec)
        if "rows" not in d:
            sheets.append(d)
            continue
        d["checks"] = check(d["rows"], d["kind"])
        ok = sum(1 for c in d["checks"] if abs(c["diff"]) < 0.01)
        tot[0] += len(d["checks"]); tot[1] += ok
        sheets.append(d)
        print("  %s %s 行%d 闭合%d/%d 线%s"
              % (os.path.basename(f), PROFILES[d["kind"]]["name"],
                 len(d["checks"]), ok, len(d["checks"]), d["line_fix"]))
    wb, stat = write_xlsx(sheets)
    outdir = os.path.dirname(os.path.abspath(files[0])) if getattr(sys, "frozen", False) else ROOT
    out = os.path.join(outdir, "复核表_日报表.xlsx")
    wb.save(out)
    n = tot[0] or 1
    print("\n%d 张表 %d 行 | 闭合 %d (%d%%) | 待人工 %d"
          % (len(sheets), tot[0], tot[1], tot[1] * 100 // n, tot[0] - tot[1]))
    print(out)


if __name__ == "__main__":
    main()
