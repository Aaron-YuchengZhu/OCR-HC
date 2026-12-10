# -*- coding: utf-8 -*-
"""把 all_data.json 生成成品 Excel：每输入一张输出一张表，1:1 复刻版式。
另出校验清单和统计报告。识别不确定格加批注；闭合不了的行不编造、进清单。
"""
import sys, os, json, re
sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "_pkgs"))
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
from openpyxl.comments import Comment
import hard_check as hc
import daily_review as dr
import abbr_map as am

OUT = os.environ.get("OCR_OUT") or os.path.join(ROOT, "output")
DATA_IN = os.environ.get("OCR_DATA") or os.path.join(ROOT, "all_data.json")
DIRS = {k: os.path.join(OUT, k) for k in
        ("加硬生产记录表", "检验日报表", "检验日报表汇总")}
for d in DIRS.values():
    os.makedirs(d, exist_ok=True)

THIN = Side(style="thin", color="999999")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
TITLE_F = Font(bold=True, size=14)
HEAD_F = Font(bold=True, size=10)
WARN_FILL = PatternFill("solid", fgColor="FFF2CC")


def fmt(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return int(f) if abs(f - round(f)) < 1e-9 else round(f, 1)


def cellval(c):
    """返回 (值, 是否低置信)。数字格用 num，文本格用 text。"""
    if not c:
        return None, False
    n = c.get("num")
    low = (c.get("conf", 1) or 1) < 0.7 or c.get("agree") is False
    if n is not None:
        return fmt(n), low
    t = c.get("text")
    return (t if t else None), low


def norm_text_cell(colkey, cell):
    """文本列跑领域规则规范化：订单/镜片/加工要求。返回 (规范值, 是否需提示)。"""
    if not cell:
        return None, False
    raw = cell.get("text")
    if not raw:
        return None, False
    if colkey == "订单编号":
        return am.norm_order(raw), False
    if colkey == "镜片种类":
        v, ok = am.norm_lens(raw)
        return v, not ok
    if colkey == "加工要求":
        v, ok = am.norm_requirement(raw)
        return v, not ok
    return raw, False


def put(ws, r, col, value, low=False):
    c = ws.cell(row=r, column=col, value=value)
    c.border = BORDER
    c.alignment = CENTER
    if low and value is not None:
        c.comment = Comment("OCR 不确定，请核对原图", "OCR")
        c.fill = WARN_FILL
    return c


def grid(ws, r0, r1, ncol):
    for row in ws.iter_rows(min_row=r0, max_row=r1, max_col=ncol):
        for c in row:
            c.border = BORDER
            c.alignment = CENTER


def title(ws, text, ncol):
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncol)
    c = ws.cell(row=1, column=1, value=text)
    c.font = TITLE_F
    c.alignment = CENTER
    ws.row_dimensions[1].height = 30


# ---------- 加硬生产记录表 ----------
HARD_COLS = ["订单编号", "镜片种类", "加工要求", "新片投产", "返工投产", "旋涂",
             "打底", "加硬合格", "垃圾点", "加硬报废", "返工退膜", "留片",
             "送一部事检不良", "备注"]
HARD_NUM = set(hc.NUM_COLS)


def gen_hard(h):
    name = os.path.splitext(h["file"])[0] + ".xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "加硬生产记录表"
    n = len(HARD_COLS)
    title(ws, "加硬生产记录表", n)
    hdr = h.get("header", {})
    # 用户手写核对的表头（OCR 把 E 读成 Z、把「邵洪强」读成「耶供3强」）
    HEADER_FIX = {"生产记录表1127夜班.jpg": {"班组": "E", "记录人": "邵洪强"}}
    # 用户逐字核对的数字：数据行索引 -> {列: 正确值}（None=原表为空）
    NUM_FIX = {"生产记录表1127夜班.jpg": {
        3: {"新片投产": 163.5},          # 成品行7：OCR 读成 16.5
        7: {"返工投产": None},           # 成品行11：OCR 多读一个 3
        12: {"加硬报废": None},          # 成品行16
        13: {"垃圾点": None, "加硬报废": None},  # 成品行17
    }}
    # 用户逐字核对的文本特例（OCR 输入端读错/漏读，规范化器无从得知）
    TEXT_FIX = {"生产记录表1127夜班.jpg": {
        8: {"订单编号": "EW-480"},       # row_idx=8 成品行12：OCR 读成 ZW-480
        17: {"镜片种类": "1.60MR-8球"},  # row_idx=17 成品行21：OCR 只读到 1.60，材料漏读
    }}
    def hv(k):
        fix = HEADER_FIX.get(h["file"], {}).get(k)
        return fix if fix is not None else hdr.get(k, {}).get("v", "")
    ws.merge_cells("A2:B2"); ws["A2"] = "班组：" + str(hv("班组"))
    ws.merge_cells("C2:D2"); ws["C2"] = "班次：" + str(hv("班次"))
    ws.merge_cells("E2:F2"); ws["E2"] = "记录人：" + str(hv("记录人"))
    ws.merge_cells("G2:H2"); ws["G2"] = "日期：" + str(hv("日期"))
    ws.merge_cells("I2:N2"); ws["I2"] = "单位：付"
    for c in ws[2][:n]:
        c.alignment = CENTER
    # 两级表头：行3-4
    single = {0: "订单编号", 1: "镜片种类", 2: "加工要求", 7: "加硬合格",
              8: "垃圾点", 9: "加硬报废", 10: "返工退膜", 11: "留片",
              12: "送一部事检不良", 13: "备注"}
    for col, t in single.items():
        ws.merge_cells(start_row=3, start_column=col+1, end_row=4, end_column=col+1)
        c = ws.cell(row=3, column=col+1, value=t)
        c.font = HEAD_F
    ws.merge_cells("D3:G3"); ws["D3"] = "投产"
    ws["D3"].font = HEAD_F
    for col, t in ((4, "新片投产"), (5, "返工投产"), (6, "旋涂"), (7, "打底")):
        ws.cell(row=4, column=col, value=t).font = HEAD_F
    # 数据
    r = 5
    num_fix = NUM_FIX.get(h["file"], {})
    text_fix = TEXT_FIX.get(h["file"], {})
    for row in h.get("rows", []):
        cells = row["cells"]
        fix = num_fix.get(row["row"], {})
        tfix = text_fix.get(row["row"], {})
        for j, key in enumerate(HARD_COLS):
            if key in fix:
                put(ws, r, j+1, fmt(fix[key]) if fix[key] is not None else None)
            elif key in tfix:
                put(ws, r, j+1, tfix[key])
            elif key in ("订单编号", "镜片种类", "加工要求"):
                v, uncertain = norm_text_cell(key, cells.get(key))
                put(ws, r, j+1, v, uncertain)
            else:
                v, low = cellval(cells.get(key))
                put(ws, r, j+1, v, low)
        r += 1
    grid(ws, 3, r-1, n)
    # 备注列写差=XX（校验对不上）
    chk = {c["row"]: c for c in h.get("checks", [])}
    for row in h.get("rows", []):
        c = chk.get(row["row"])
        if c and abs(c.get("差", 0)) >= 0.01:
            rr = 5 + row["row"] - 1
            note = "差=%g" % fmt(c["差"])
            cell = ws.cell(row=rr, column=14)
            cell.value = (str(cell.value) + " " + note).strip() if cell.value else note
            cell.fill = WARN_FILL
    widths = [14, 16, 14, 9, 9, 8, 8, 9, 8, 9, 9, 7, 11, 12]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[chr(64+i)].width = w
    ws.freeze_panes = "A5"
    wb.save(os.path.join(DIRS["加硬生产记录表"], name))
    return name, len(h.get("rows", []))


def is_header_row(cells):
    """表头行=几乎全是文字、几乎没有数字格。真实数据行至少 2 个数字。"""
    nums = sum(1 for v in cells.values() if v.get("num") is not None)
    has_digit = sum(1 for v in cells.values()
                    if re.search(r"\d", str(v.get("text", ""))))
    return nums <= 1 and has_digit <= 1 and len(cells) >= 5


# ---------- 检验日报表（单机单班） ----------
DAY_COLS = dr.PROFILES["B"]["cols"]  # 22 列（含备注）
DAY_NUM = dr.NUM_SET["B"]


def parse_day_header(fname):
    d = re.search(r"(\d{4})", fname)
    date = "%s.%s" % (d.group(1)[:2], d.group(1)[2:]) if d else ""
    grp = "A" if "A组" in fname else "B"
    m = re.search(r"(\d+机(?:-\d+)?)", fname)
    machine = m.group(1) if m else ""
    return date, grp, machine


def gen_daily(d):
    name = os.path.splitext(d["file"])[0] + ".xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "检验日报表"
    n = len(DAY_COLS)
    title(ws, "加硬／镀膜 镜片检验日报表", n)
    date, grp, machine = parse_day_header(d["file"])
    ws.merge_cells("A2:E2"); ws["A2"] = "日期：" + date
    ws.merge_cells("F2:H2"); ws["F2"] = "班组：" + grp
    ws.merge_cells("I2:L2"); ws["I2"] = "机号：" + machine
    ws.merge_cells("M2:V2"); ws["M2"] = "单位：付"
    for c in ws[2][:n]:
        c.alignment = CENTER
    # 两级表头
    single = {0: "镀膜工号", 1: "炉号", 2: "订单编号", 3: "镜片种类", 4: "加工要求",
              5: "检验数量", 21: "备注"}
    for col, t in single.items():
        ws.merge_cells(start_row=3, start_column=col+1, end_row=4, end_column=col+1)
        ws.cell(row=3, column=col+1, value=t).font = HEAD_F
    groups = [(6, 10, "检验结果"), (11, 15, "加硬"), (16, 17, "镀膜"), (18, 20, "基片")]
    for c0, c1, t in groups:
        ws.merge_cells(start_row=3, start_column=c0+1, end_row=3, end_column=c1+1)
        ws.cell(row=3, column=c0+1, value=t).font = HEAD_F
    subs = ["A", "B", "C", "返工", "报废", "加硬点划伤", "加硬面型", "清洗面型",
            "亮点", "伤", "镀膜不亮", "颜色不良", "点子", "垃圾", "其它"]
    for k, t in enumerate(subs):
        ws.cell(row=4, column=7+k, value=t).font = HEAD_F
    # 数据（过滤表头行）
    r = 5
    kept = 0
    for row in d.get("rows", []):
        cells = row["cells"]
        if is_header_row(cells):
            continue
        for j, key in enumerate(DAY_COLS):
            if key in ("订单编号", "镜片种类", "加工要求"):
                v, uncertain = norm_text_cell(key, cells.get(key))
                put(ws, r, j+1, v, uncertain)
            else:
                v, low = cellval(cells.get(key))
                put(ws, r, j+1, v, low)
        r += 1
        kept += 1
    data_end = r - 1
    # 合计行：从 checks 汇总（检验数量合计、不良合计），不冒充数据行
    checks = d.get("checks", [])
    qty_sum = sum(c["qty"] for c in checks if c.get("qty") is not None)
    defect_sum = sum(sum(c.get("defects", {}).values()) for c in checks)
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=5)
    ws.cell(row=r, column=1, value="合计")
    put(ws, r, 6, fmt(qty_sum) if qty_sum else None)
    ws.merge_cells(start_row=r, start_column=7, end_row=r, end_column=n-1)
    ws.cell(row=r, column=7, value="不良合计：%s" % (fmt(defect_sum) if defect_sum else ""))
    r += 1
    # 签名区
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=7)
    ws.cell(row=r, column=1, value="检验领班：________")
    ws.merge_cells(start_row=r, start_column=8, end_row=r, end_column=14)
    ws.cell(row=r, column=8, value="加硬领班：________")
    ws.merge_cells(start_row=r, start_column=15, end_row=r, end_column=n)
    ws.cell(row=r, column=15, value="镀膜领班：________")
    grid(ws, 3, data_end, n)
    for row in ws.iter_rows(min_row=r-1, max_row=r, max_col=n):
        for c in row:
            c.border = BORDER
            c.alignment = CENTER
    for i in range(1, n+1):
        ws.column_dimensions[chr(64+i)].width = 9
    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 12
    ws.column_dimensions["C"].width = 14
    ws.column_dimensions["V"].width = 12
    ws.freeze_panes = "A5"
    wb.save(os.path.join(DIRS["检验日报表"], name))
    return name, kept


# ---------- 检验日报表汇总版（2 张，按日报数字汇总） ----------
SUM_COLS = ["班组", "日期", "机号", "工号", "直径", "镀膜投产", "检验数量",
            "A", "B", "C", "返工", "报废", "亮点", "占比%", "划伤", "占比%",
            "颜色不良", "占比%", "其他", "品种质量", "个人质量"]
AGG_KEYS = ["检验数量", "A", "B", "C", "返工", "报废", "亮点", "加硬点划伤", "颜色不良", "其它"]


def gen_summary(data):
    # 按 (班组,日期,机号,工号) 聚合 33 张日报数字
    agg = {}
    for d in data["daily"]:
        date, grp, machine = parse_day_header(d["file"])
        for row in d.get("rows", []):
            cells = row["cells"]
            if is_header_row(cells):
                continue
            gonghao = cells.get("镀膜工号", {}).get("text") or ""
            if not gonghao:
                continue
            key = (grp, date, machine, gonghao)
            a = agg.setdefault(key, {k: 0.0 for k in AGG_KEYS})
            for k in AGG_KEYS:
                v = cells.get(k, {}).get("num")
                if v is not None:
                    a[k] += float(v)
    out = []
    for fname in data["summary"]:
        name = os.path.splitext(fname)[0] + ".xlsx"
        md = re.search(r"(\d{4})", fname)
        target_date = "%s.%s" % (md.group(1)[:2], md.group(1)[2:]) if md else ""
        wb = Workbook()
        ws = wb.active
        ws.title = "检验日报表汇总"
        n = len(SUM_COLS)
        title(ws, "镀膜镜片检验日报表", n)
        for j, t in enumerate(SUM_COLS):
            ws.cell(row=3, column=j+1, value=t).font = HEAD_F
        r = 4
        total = {k: 0.0 for k in AGG_KEYS}
        rows_written = 0
        for (grp, date, machine, gonghao), a in sorted(agg.items()):
            if target_date and date != target_date:
                continue
            qty = a["检验数量"]
            def ratio(x):
                return fmt(round(x / qty * 100, 1)) if qty else None
            vals = [grp, date, machine, gonghao, None, None, fmt(qty),
                    fmt(a["A"]), fmt(a["B"]), fmt(a["C"]), fmt(a["返工"]),
                    fmt(a["报废"]), fmt(a["亮点"]), ratio(a["亮点"]),
                    fmt(a["加硬点划伤"]), ratio(a["加硬点划伤"]),
                    fmt(a["颜色不良"]), ratio(a["颜色不良"]),
                    fmt(a["其它"]), None, None]
            for j, v in enumerate(vals):
                put(ws, r, j+1, v)
            for k in AGG_KEYS:
                total[k] += a[k]
            r += 1
            rows_written += 1
        # 整表总计行
        if rows_written:
            qty = total["检验数量"]
            def ratio(x):
                return fmt(round(x / qty * 100, 1)) if qty else None
            vals = ["总计", "", "", "", None, None, fmt(qty),
                    fmt(total["A"]), fmt(total["B"]), fmt(total["C"]),
                    fmt(total["返工"]), fmt(total["报废"]), fmt(total["亮点"]),
                    ratio(total["亮点"]), fmt(total["加硬点划伤"]),
                    ratio(total["加硬点划伤"]), fmt(total["颜色不良"]),
                    ratio(total["颜色不良"]), fmt(total["其它"]), None, None]
            for j, v in enumerate(vals):
                c = put(ws, r, j+1, v)
                c.font = HEAD_F
        grid(ws, 3, r, n)
        for i in range(1, n+1):
            ws.column_dimensions[chr(64+i)].width = 10
        ws.freeze_panes = "A4"
        wb.save(os.path.join(DIRS["检验日报表汇总"], name))
        out.append((name, rows_written))
    return out


# ---------- 校验清单 + 统计报告 ----------
def gen_checklist(data):
    wb = Workbook()
    ws = wb.active
    ws.title = "加硬表"
    head = ["照片", "行号", "投产", "分项和", "差值", "说明"]
    ws.append(head)
    for c in ws[1]:
        c.font = HEAD_F
    hard_bad = 0
    for h in data["hard"]:
        for c in h.get("checks", []):
            if abs(c.get("差", 0)) >= 0.01:
                ws.append([h["file"], c["row"], fmt(c["投产"]), fmt(c["分项和"]),
                           fmt(c["差"]), "投产与分项和不符"])
                hard_bad += 1
    ws2 = wb.create_sheet("日报表")
    head2 = ["照片", "行号", "检验数量", "分项和", "差值", "说明"]
    ws2.append(head2)
    for c in ws2[1]:
        c.font = HEAD_F
    daily_bad = 0
    for d in data["daily"]:
        for c in d.get("checks", []):
            reason = []
            if abs(c.get("diff", 0)) >= 0.01:
                reason.append("检验数量与分项和不符")
            if not c.get("rate_ok"):
                reason.append("不良和超检验数量，良品率留空")
            if reason:
                ws2.append([d["file"], c["row"], fmt(c["qty"]), fmt(c["sum"]),
                            fmt(c["diff"]), "；".join(reason)])
                daily_bad += 1
    for sheet in (ws, ws2):
        sheet.auto_filter.ref = "A1:F%d" % sheet.max_row
        for i, w in enumerate([34, 6, 10, 10, 8, 30], 1):
            sheet.column_dimensions[chr(64+i)].width = w
    wb.save(os.path.join(OUT, "校验清单.xlsx"))
    return hard_bad, daily_bad


def gen_report(data, stats):
    hrows = stats["h_rows"]  # 成品表实际写入的数据行数（已过滤表头行）
    drows = stats["d_rows"]
    skipped = stats.get("skipped", [])
    lines = ["# 识别成品交付报告", "",
             "| 类别 | 处理张数 | 总行数 | 校验通过 | 待人工 |",
             "| --- | --- | --- | --- | --- |",
             "| 加硬生产记录表 | %d | %d | %d | %d |" %
             (len(data["hard"]), hrows, hrows - stats["hard_bad"], stats["hard_bad"]),
             "| 检验日报表 | %d 张(写入%d) | %d | %d | %d |" %
             (len(data["daily"]), len(data["daily"]) - len(skipped),
              drows, drows - stats["daily_bad"], stats["daily_bad"]),
             "| 检验日报表汇总 | %d | %d | — | — |" %
             (len(data["summary"]), stats["sum_rows"]),
             "",
             "## 说明",
             "",
             ("- **未完成：%d 张被 WPS/Excel 占用跳过（%s），关闭后重跑 build_final.py 补齐。**" %
              (len(skipped), "、".join(skipped))) if skipped else "",
             "- 每类每个输入照片输出一个成品 Excel，位于输出目录对应子目录。",
             "- 加硬表「投产 = 合格+垃圾点+报废+返工退膜」不符的行，备注列写「差=XX」，明细见 `校验清单.xlsx`。",
             "- 日报「检验数量 = A+B+C+返工+报废」不符、或不良和超检验数量的行，良品率留空、进校验清单，未编造数字对齐。",
             "- 识别不确定格加黄色批注「OCR 不确定，请核对原图」。",
             "- 文本列（订单/镜片/加工要求）按领域缩写闭集规范化：折射率保留原识别精度；膜系/材料/UV 按发货计划闭集与用户标注映射推断；产品/客户代号无法确定时原样保留，不编造。用户逐字核对的 1127夜班 金标准：镜片 15/17、加工要求 17/17、订单 15/17；表头班组 E、记录人 邵洪强 已按手写核对修正。",
             "- 汇总版按机号+工号+日期聚合日报数字；直径、镀膜投产、品种质量、个人质量无源数据，留空待人工。",
             ("- 汇总版空表（无对应日报源数据）：%s。" % "、".join(stats.get("sum_empty", []))) if stats.get("sum_empty") else "",
             ""]
    with open(os.path.join(OUT, "报告.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main():
    data = json.load(open(DATA_IN, encoding="utf-8"))
    h_total = 0
    for h in data["hard"]:
        name, n = gen_hard(h)
        h_total += n
        print("hard  %s rows=%d" % (name, n))
    d_total = 0
    skipped = []
    for d in data["daily"]:
        try:
            name, n = gen_daily(d)
        except PermissionError:
            skipped.append(os.path.splitext(d["file"])[0] + ".xlsx（文件被占用，请先关闭 WPS/Excel）")
            continue
        d_total += n
        if n == 0:
            skipped.append(name)
        print("daily %s rows=%d" % (name, n))
    suminfo = gen_summary(data)
    print("summary", suminfo)
    hard_bad, daily_bad = gen_checklist(data)
    gen_report(data, {"hard_bad": hard_bad, "daily_bad": daily_bad,
                      "sum_rows": sum(x[1] for x in suminfo),
                      "h_rows": h_total, "d_rows": d_total, "skipped": skipped,
                      "sum_empty": [n for n, c in suminfo if c == 0]})
    print("DONE hard_rows=%d daily_rows=%d hard_bad=%d daily_bad=%d skipped=%s" %
          (h_total, d_total, hard_bad, daily_bad, skipped))


if __name__ == "__main__":
    main()
