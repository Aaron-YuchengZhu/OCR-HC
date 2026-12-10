# -*- coding: utf-8 -*-
"""把手写加硬生产记录表照片 → 可复核的 Excel。

业务人员的界面就是 Excel 本身。三种标记：
  整行黄  = 算术不闭合，需人工核对
  整行蓝  = 算术不闭合但守恒式反推修好了（原值在批注里）
  整行绿  = 算术闭合，可直接用
  单格黄  = 该格 OCR 自己不确定（三视图不一致或置信度低），重点看
  整列灰  = 中文列 OCR 不可靠，只作参考，要人工填

数字列实测很准（8 行 8 行闭合），中文列实测全废（`订单编号` 读成 `订单子`），
所以两者必须分开对待，不能拿同一个置信度糊在一起。

用法:
    set PYTHONPATH=F:/WorkSpace/镀膜加硬/_pkgs
    python ocr_review.py                    # 扫 _extract/手写生产表/
    python ocr_review.py --selftest
"""
import sys, os, glob
sys.stdout.reconfigure(encoding="utf-8")

from openpyxl import Workbook
from openpyxl.styles import PatternFill, Font, Alignment
from openpyxl.comments import Comment
from openpyxl.worksheet.datavalidation import DataValidation

import hard_check as hc
import field_match as fm
import daily_review as dr

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "复核表.xlsx")

GREEN = PatternFill("solid", fgColor="C6EFCE")   # 闭合
YELLOW = PatternFill("solid", fgColor="FFEB9C")  # 待人工 / 该格可疑
BLUE = PatternFill("solid", fgColor="BDD7EE")    # 已纠错
GREY = PatternFill("solid", fgColor="E7E6E6")    # 无从校验 / 列不可靠

# 表头四字段插在「行」后面；状态/说明仍在最末两列，索引公式不用动
HEADER_COLS = ("班组", "班次", "记录人", "日期")
TEXT_COLS = ("订单编号", "镜片种类", "加工要求")
NUM_COLS = tuple(hc.NUM_COLS)
HEAD = ["照片", "行", *HEADER_COLS, *TEXT_COLS, *NUM_COLS, "状态", "说明"]
RIGHT = ("加硬合格", "垃圾点", "加硬报废", "返工退膜")
STATES = ("待人工", "已纠错", "无从校验", "OK")


def suspect(c):
    """该格 OCR 自己都没把握。三视图不一致比低置信度更可疑。

    空单元格不算可疑——工人没填就是没填。少了这个判断，`conf` 缺失会
    让 `(None or 0) < 0.7` 成立，整列空白全标黄，真正该看的 8% 被淹没。
    """
    if not c or c.get("num") is None:
        return False
    return c.get("agree") is False or (c.get("conf") or 0) < 0.7


def apply_repair(cells, rep):
    """把唯一候选写回格子。返回 (改了没有, 说明文本)。"""
    if not rep:
        return False, ""
    k, old, new, _ = rep
    cells.setdefault(k, {})
    cells[k]["orig"] = old
    cells[k]["num"] = new
    cells[k]["text"] = "%g" % new
    return True, "%s %g→%g" % (k, old, new)


def match_text(cells, vocab):
    """把中文列的 OCR 读数吸附到闭集。返回 {列名: (值, 候选)}。

    三列都是闭集，不是自由文本：加工要求只有 9 种短形式、镜片种类是
    「折射率+面型+-数字+后缀」的固定语法、订单编号来自已知单号表。
    但命中不了就别硬填——候选交人点选，比猜错强。
    """
    out = {}
    t = cells.get("加工要求", {}).get("text") or ""
    v, d, cands = fm.match_requirement(t)
    out["加工要求"] = (v, cands)

    t = cells.get("订单编号", {}).get("text") or ""
    v, d, cands = fm.match_order(t, vocab)
    out["订单编号"] = (v, cands)

    t = cells.get("镜片种类", {}).get("text") or ""
    out["镜片种类"] = (fm.match_lens(t), [])
    return out


def classify(cells, chk):
    """一行该算什么状态。返回 (状态, 说明, 底色)。"""
    # 右边只填了 0~1 列时「投产=合格」自动闭合，什么也证明不了。
    # 这种行标绿会让人以为验过了，必须单列一类。
    filled = sum(1 for k in RIGHT if cells.get(k, {}).get("num") is not None)
    if abs(chk["差"]) < 0.01:
        if filled <= 1:
            return "无从校验", "只填了投产和合格，没有分项可验", GREY
        return "OK", "", GREEN
    done, note = apply_repair(cells, hc.unique_repair(chk["repair"]))
    if done:
        return "已纠错", note, BLUE
    note = "投产%g 与分项和%g 差%g" % (chk["投产"], chk["分项和"], chk["差"])
    # 差额正好等于某一列时，把线索写出来，人不用再心算
    for k in ("送一部事检不良", "留片"):
        v = cells.get(k, {}).get("num")
        if v and abs(abs(chk["差"]) - v) < 0.01:
            note += "（差额正好等于%s，可能是公式少算了这列）" % k
    return "待人工", note, YELLOW


def build(sheets, vocab=None, headers=None):
    """sheets = [hard_check.extract() 的结果]。返回 (Workbook, stat, tot)。

    按状态排序 + 开筛选 + 照片列可点开原图。乱序平铺的表格没人会从头看到尾。
    headers = {照片文件名: fm.match_header(整页 OCR 文本)}。
    """
    vocab = vocab or set()
    headers = headers or {}
    wb = Workbook()
    ws = wb.active
    ws.title = "待复核"
    ws.append(HEAD)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center", wrap_text=True)
    for c in ws[1][2:2 + len(HEADER_COLS)]:
        c.comment = Comment("表头四字段由整页 OCR 读取；低置信度（班次60/记录人一字）标黄",
                            "ocr")
    for c in ws[1][2 + len(HEADER_COLS):2 + len(HEADER_COLS) + len(TEXT_COLS)]:
        c.comment = Comment("闭集命中写值（绿），命不中留原读（黄）并给候选", "ocr")

    # 三列都是闭集，所以给下拉——44% 的加工要求命中不了，让工人从 9 个值里点
    # 比对着墨团猜快得多。下拉不阻止粘贴/手输，只是给个正确选项。
    dv = {
        "加工要求": DataValidation(type="list", allow_blank=True,
                                   formula1='"%s"' % ",".join(fm.REQ_LATIN)),
        "镜片种类": DataValidation(type="list", allow_blank=True,
                                   formula1='"%s"' % ",".join(
                                       fm.REFRACT_FMT[v] for v in fm.REFRACT)),
    }
    for col, v in dv.items():
        v.error, v.errorTitle = "请从列表选", "值不在闭集内"
        v.prompt, v.promptTitle = "从列表选", col
        ws.add_data_validation(v)
        j = HEAD.index(col) + 1
        v.add("%s2:%s1048576" % (chr(64 + j), chr(64 + j)))

    recs, stat = [], {}
    for s in sheets:
        if "rows" not in s:                      # 网格失败的图，单独记
            recs.append({"pri": 9, "file": s["file"], "row": "-", "cells": {},
                         "state": "网格失败", "note": s.get("error", ""),
                         "fill": YELLOW})
            stat["网格失败"] = stat.get("网格失败", 0) + 1
            continue
        checks = {c["row"]: c for c in s["checks"]}
        for r in s["rows"]:
            chk = checks.get(r["row"])
            if chk is None:                      # 没有数字列的行（表头/空白）
                continue
            state, note, fill = classify(r["cells"], chk)
            stat[state] = stat.get(state, 0) + 1
            recs.append({"pri": STATES.index(state), "file": s["file"],
                         "row": r["row"], "cells": r["cells"],
                         "state": state, "note": note, "fill": fill})

    recs.sort(key=lambda x: (x["pri"], x["file"],
                             x["row"] if isinstance(x["row"], int) else 0))
    for rec in recs:
        cells = rec["cells"]
        ws.append([rec["file"], rec["row"]])
        n = ws.max_row
        matched = match_text(cells, vocab)
        hdr = headers.get(rec["file"], {})
        for j, col in enumerate(HEAD[2:-2], start=3):
            c = cells.get(col, {})
            cell = ws.cell(row=n, column=j)
            if col in HEADER_COLS:
                v, conf = hdr.get(col, (None, 0))
                cell.value = v
                if v is not None and conf < 0.5:
                    cell.fill = YELLOW
                elif v is not None:
                    cell.fill = GREEN
                continue
            if col in NUM_COLS:
                v = c.get("num")
                cell.value = v if v is not None else (c.get("text") or "")
                if suspect(c):
                    cell.fill = YELLOW
                if "orig" in c:
                    cell.comment = Comment("OCR 原读 %g" % c["orig"], "ocr")
                continue
            # 中文列：闭集命中的写值，命不中的留原读 + 候选，交人点选
            raw = c.get("text") or ""
            val, cands = matched.get(col, (None, []))
            if col == "镜片种类" and val:
                cell.value = " / ".join(
                    "%s %s" % (k, v[0]) for k, v in val.items())
                cell.fill = GREEN
                continue
            if val:
                cell.value = val
                cell.fill = GREEN
            elif raw:
                cell.value = raw
                cell.fill = YELLOW
            if cands:
                cell.comment = Comment("候选：%s（原读 %r）"
                                       % (" / ".join(cands), raw), "ocr")
            elif raw:
                cell.comment = Comment("原读 %r，无匹配候选，请人工填" % raw, "ocr")
        ws.cell(row=n, column=len(HEAD) - 1, value=rec["state"])
        ws.cell(row=n, column=len(HEAD), value=rec["note"])
        for j in (len(HEAD) - 1, len(HEAD)):
            ws.cell(row=n, column=j).fill = rec["fill"]
        # 照片列做成超链接，点开就是原图——复核时人要靠原图判读
        h = ws.cell(row=n, column=1)
        h.hyperlink = os.path.join(hc.IMG_DIR, rec["file"])
        h.font = Font(color="0563C1", underline="single")

    for r in ws.iter_rows(min_row=2, min_col=len(HEAD), max_col=len(HEAD)):
        for c in r:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.auto_filter.ref = "A1:%s%d" % (chr(64 + len(HEAD)), ws.max_row)
    ws.freeze_panes = "C2"
    widths = ([22, 5] + [8, 8, 12, 10] + [15, 24, 16]
              + [10] * len(NUM_COLS) + [9, 60])
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[chr(64 + i)].width = w

    # 汇总页
    w2 = wb.create_sheet("汇总")
    w2.append(["照片", "可校验行", "直接确认", "纠错后确认", "无从校验", "待人工"])
    for c in w2[1]:
        c.font = Font(bold=True)
    tot = [0, 0, 0, 0, 0]
    for s in sheets:
        if "rows" not in s:
            w2.append([s["file"], 0, 0, 0, 0, 0])
            continue
        byrow = {c["row"]: c for c in s["checks"]}
        cnt = {"OK": 0, "已纠错": 0, "无从校验": 0, "待人工": 0}
        for r in s["rows"]:
            chk = byrow.get(r["row"])
            if chk is None:
                continue
            # 用副本，免得把纠错写回去影响待复核页
            state, _, _ = classify({k: dict(v) for k, v in r["cells"].items()}, chk)
            cnt[state] += 1
        row = [s["file"], sum(cnt.values()), cnt["OK"], cnt["OK"] + cnt["已纠错"],
               cnt["无从校验"], cnt["待人工"]]
        w2.append(row)
        for i, v in enumerate(row[1:]):
            tot[i] += v
    w2.append(["合计", *tot])
    for c in w2[w2.max_row]:
        c.font = Font(bold=True)
    n = tot[0] or 1
    w2.append([])
    w2.append(["确认率", "%.0f%%" % (tot[2] / n * 100)])
    w2.append(["口径", "确认率 = (直接确认+纠错后确认) / 可校验行，不含无从校验"])
    w2.append(["标记", "绿=算术闭合 蓝=守恒式纠错(原值见批注) "
                      "灰=无从校验/中文列不可靠 黄=待人工"])
    for i, w in enumerate((24, 12, 12, 14, 12, 10), start=1):
        w2.column_dimensions[chr(64 + i)].width = w
    return wb, stat, tot


def selftest():
    """不跑 OCR，用构造数据验 Excel 输出结构。"""
    def cell(v, conf=0.99, agree=True):
        return {"text": "%g" % v, "num": float(v), "conf": conf, "agree": agree}

    sheets = [{
        "file": "t.jpg", "checks": [],
        "rows": [
            # 正常闭合
            {"row": 1, "cells": {"新片投产": cell(1137), "加硬合格": cell(1118),
                                 "垃圾点": cell(10.5), "加硬报废": cell(4.5),
                                 "返工退膜": cell(4)}},
            # 报废读成 1 但 conf 低 → 应被纠错成 0（50 = 50 + 0）
            {"row": 2, "cells": {"新片投产": cell(50), "加硬合格": cell(50),
                                 "加硬报废": {"text": "1", "num": 1.0,
                                            "conf": 0.6, "agree": False}}},
            # 全高置信度但不闭合 → 待人工
            {"row": 3, "cells": {"新片投产": cell(49), "加硬合格": cell(47.5),
                                 "加硬报废": cell(1.5), "垃圾点": cell(7)}},
            # 只填投产和合格 → 无从校验，不能算确认
            {"row": 4, "cells": {"新片投产": cell(4), "加硬合格": cell(4)}},
        ],
    }, {"file": "bad.jpg", "error": "grid fail ys=0 xs=0"}]
    sheets[0]["checks"] = hc.check_arithmetic(sheets[0]["rows"])
    wb, stat, tot = build(sheets)
    ws = wb["待复核"]
    rows = list(ws.values)
    assert rows[0][:2] == ("照片", "行"), rows[0]
    # 排序：待人工 → 已纠错 → 无从校验 → OK → 网格失败
    states = [r[len(HEAD) - 2] for r in rows[1:]]
    assert states == ["待人工", "已纠错", "无从校验", "OK", "网格失败"], states
    assert tot[0] == 4 and tot[2] == 2 and tot[3] == 1, tot
    # 纠错的原值必须留在批注里
    fixrow = next(r for r in ws.iter_rows(min_row=2)
                  if r[len(HEAD) - 2].value == "已纠错")
    cm = [c.comment for c in fixrow if c.comment]
    assert cm and "1" in cm[0].text, cm
    # 低置信度格单独标黄，且中文列恒灰
    susp = [c for r in ws.iter_rows(min_row=2) for c in r
            if c.fill.fgColor.rgb == "00FFEB9C"]
    assert susp, "低置信度格没标黄"
    print("selftest OK")


def main():
    if "--selftest" in sys.argv:
        return selftest()

    # 拖拽照片/文件夹到 exe 上即可，不带参数则扫当前目录（不是 _MEIPASS）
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
        print("没找到照片。把照片或文件夹拖到这个程序上，或把照片放到当前目录：%s" % default)
        input("按回车退出...")
        return

    rec, cats = hc.load_rec(), hc.load_abbr()
    vocab = fm.load_order_vocab()
    detector, headers, sheets, daily_sheets = None, {}, [], []
    for f in files:
        img = hc.imread_u(f)
        if hc.is_hard_sheet(img):
            if detector is None:           # 整页 OCR 只读表头（印刷体），懒加载
                from rapidocr import RapidOCR
                detector = RapidOCR()
            hdr_res = detector(img[:img.shape[0] // 8])
            headers[os.path.basename(f)] = fm.match_header(" ".join(hdr_res.txts))
            d = hc.extract(f, rec, cats)
            if "rows" in d:
                d["checks"] = hc.check_arithmetic(d["rows"])
            sheets.append(d)
            print("  加硬 %s 行%d" % (os.path.basename(f), len(d.get("checks", []))))
        else:
            d = dr.extract(f, rec)
            if "rows" in d:
                d["checks"] = dr.check(d["rows"], d["kind"])
            daily_sheets.append(d)
            print("  日报 %s 行%d" % (os.path.basename(f), len(d.get("checks", []))))
    # frozen 模式下 OUT 的 ROOT 是 _MEIPASS（临时目录，退出就没了），
    # 必须写到照片所在目录，否则结果随程序退出一起消失。
    outdir = os.path.dirname(os.path.abspath(files[0]))
    wrote = False
    if sheets:
        wb, stat, tot = build(sheets, vocab, headers)
        out = os.path.join(outdir, "复核表.xlsx") if getattr(sys, "frozen", False) else OUT
        wb.save(out)
        wrote = True
        n = tot[0] or 1
        print("\n加硬表 %d 张 %d 行 | 确认率 %.0f%%（直接 %d / 纠错 %d / 无从校验 %d / 待人工 %d）"
              % (len(sheets), tot[0], tot[2] / n * 100, tot[1], tot[2] - tot[1],
                 tot[3], tot[4]))
        print(out)
    if daily_sheets:
        wb2, _ = dr.write_xlsx(daily_sheets)
        out2 = os.path.join(outdir, "复核表_日报表.xlsx")
        wb2.save(out2)
        wrote = True
        nrow = sum(len(d.get("checks", [])) for d in daily_sheets)
        nok = sum(sum(1 for c in d.get("checks", []) if abs(c["diff"]) < 0.01)
                  for d in daily_sheets)
        print("\n日报表 %d 张 %d 行 | 闭合 %d (%d%%)"
              % (len(daily_sheets), nrow, nok, (nok * 100 // nrow) if nrow else 0))
        print(out2)
    if not wrote:
        print("没识别到加硬表或日报表。")
    if getattr(sys, "frozen", False):
        input("按回车退出...")


if __name__ == "__main__":
    main()
