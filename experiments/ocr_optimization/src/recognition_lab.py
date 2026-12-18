# -*- coding: utf-8 -*-
"""包装生产 recognize 的取格逻辑，输出可复现的实验记录。

只读生产代码：调用 recognize / abbr_map 的纯函数，不改、不写任何生产文件。
对每个格子保留并落盘：原图路径、切分坐标、bbox、原始 crop、tight_crop/red_clean、
_views 全部视图、RapidOCR 各视图原始识别文本+置信度、cell_text 选中结果、
abbr_map 结果、Golden 真值。
"""
import hashlib
import json
from pathlib import Path

import cv2

import recognize as R

TEXT_FIELDS = ("订单编号", "镜片种类", "加工要求")
HARD_COLS = R.HARD_COLS if hasattr(R, "HARD_COLS") else R.COLS


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def code_versions(scripts_dir):
    """返回生产代码 sha256（T2 改动后对比用）。"""
    return {name: _sha(Path(scripts_dir) / name)
            for name in ("recognize.py", "abbr_map.py", "day_rules.py")}


def golden_truth_index(golden):
    """建立 成品行号 -> {text:[订单,镜片,加工], num:{中文列:值}, raw:{中文列:OCR文本}}。

    expect.text 共 17 条（成品行 5..21，k=1..17）；expect.num 的键是成品行号，
    列号是 1-based（对应 HARD_COLS）。raw 来自 sheet.rows（golden 里记录的输入 OCR 原文）。
    """
    gtext = golden["expect"]["text"]
    gnum = golden["expect"]["num"]
    idx = {}
    for k, tri in enumerate(gtext, 1):                 # k = sheet row (1..17)
        idx[k + 4] = {"sheet_row": k, "text": list(tri), "num": {}, "raw": {}, "sheet_num": {}}
    for row_s, cols in gnum.items():
        rec = idx.setdefault(int(row_s), {"sheet_row": int(row_s) - 4,
                                          "text": None, "num": {}, "raw": {}, "sheet_num": {}})
        for col_s, val in cols.items():
            ci = int(col_s) - 1
            if 0 <= ci < len(HARD_COLS):
                rec["num"][HARD_COLS[ci]] = val
    for row in golden["sheet"]["rows"]:
        k = row["row"]
        row_idx = idx.setdefault(k + 4, {"sheet_row": k, "text": None, "num": {},
                                         "raw": {}, "sheet_num": {}})
        row_idx.setdefault("sheet_num", {})
        for field, cell in row["cells"].items():
            idx[k + 4]["raw"][field] = cell.get("text")
            idx[k + 4]["sheet_num"][field] = cell.get("num")
    return idx


def _save_img(arr, path):
    if arr is None:
        return None
    cv2.imencode(".png", arr)[1].tofile(str(path))
    return str(path)


def _ocr(rec, img):
    """调用 RapidOCR，返回 (best_text, best_conf, all_pairs)。"""
    if img is None or img.size == 0:
        return "", 0.0, []
    res = rec(img)
    txts = getattr(res, "txts", None) or ()
    scores = getattr(res, "scores", None) or ()
    pairs = [(str(t), float(s)) for t, s in zip(txts, scores)]
    if not pairs:
        return "", 0.0, []
    i = max(range(len(pairs)), key=lambda k: pairs[k][1])
    return pairs[i][0], pairs[i][1], pairs


def _view_dict(rec, crop):
    """生产 _views 的三视图 + 紧裁后三视图，各自 OCR 原始文本/置信度。"""
    out = {}
    for idx, v in enumerate(R._views(crop)):
        t, s, allp = _ocr(rec, v)
        out["view_%d" % idx] = {"text": t, "conf": round(s, 4), "all": allp,
                                "shape": list(v.shape)}
    tight = R.tight_crop(crop)
    if tight is not None:
        for idx, v in enumerate(R._views(tight)):
            t, s, allp = _ocr(rec, v)
            out["tight_view_%d" % idx] = {"text": t, "conf": round(s, 4),
                                          "all": allp, "shape": list(v.shape)}
    return out


def _normalize(field, raw, num):
    """复刻生产 norm_text_cell：文本列跑 abbr_map，数字列取 num。"""
    if field in TEXT_FIELDS:
        v, uncertain = R.norm_text_cell(field, {"text": raw or ""})
        return v, bool(uncertain)
    return num, False


def _production_filter(cells):
    """复刻 recognize.extract 里的行过滤，决定某 ys 区间是否算一条数据行。"""
    if not cells:
        return False
    first = cells.get("订单编号", {}).get("text", "")
    nnum = sum(1 for v in cells.values() if v["num"] is not None)
    exact = sum(1 for k in TEXT_FIELDS
                if (cells.get(k, {}).get("text") or "").strip() == k)
    if exact >= 2:
        return False
    if any(w in first for w in R.HEADER_WORDS) and nnum == 0:
        return False
    if nnum == 0 and len(cells) <= 2:
        return False
    if not any(cells.get(k, {}).get("text") for k in ("订单编号", "镜片种类")):
        return False
    return True


def run_baseline(image_path, golden, artifacts_dir, scripts_dir=None, save_images=True,
                 row_start=None, row_end=None):
    """跑一遍 A（生产基线），逐格记录全部中间产物。单遍 OCR。

    返回 (records, meta)。records 每格一条 dict；meta 含路径、sha、网格坐标、行映射。
    """
    artifacts = Path(artifacts_dir)
    artifacts.mkdir(parents=True, exist_ok=True)
    if scripts_dir is None:
        scripts_dir = Path(image_path).parents[4] / "production" / "加硬表识别" / "scripts"

    img = R.imread_u(str(image_path))
    ys, xs0 = R.lines_v2(img)
    xs, add, drop = R.fix_lines(xs0)
    rec = R.load_rec()

    truth = golden_truth_index(golden)
    grid_to_成品 = {}
    cell_cache = {}

    # 1127夜班：grid_i=1..17 对应 expect.text 17 行（成品行 5..21）。
    # 默认全扫；notebook 可传 row_start=1,row_end=18 省算力。
    lo = row_start if row_start is not None else 0
    hi = row_end if row_end is not None else len(ys) - 1

    prod_row = 0
    for i in range(lo, hi):
        # 1127夜班：grid_i=1 对应生产第1行（成品行5）；成品行 = grid_i + 4
        成品行_for_i = i + 4
        cells = {}
        for j in range(min(len(R.COLS), len(xs) - 1)):
            y0, y1 = ys[i] + 3, ys[i + 1] - 3
            x0, x1 = xs[j] + 3, xs[j + 1] - 3
            field = R.COLS[j]
            if y1 - y0 < 10 or x1 - x0 < 10:
                continue
            crop = img[y0:y1, x0:x1]
            red = R.red_clean(crop)
            tight = R.tight_crop(crop)
            selected, conf, agree = R.cell_text(rec, crop)   # 生产选中结果（唯一真源）
            num = R.parse_number(selected) if field in R.NUM_COLS else None
            final, uncertain = _normalize(field, selected, num)
            views = _view_dict(rec, crop)                    # 捕捉每视图原文
            rec_row = dict(
                row=i, grid_j=j, field=field,
                bbox=[int(x0), int(y0), int(x1), int(y1)],
                source_image=str(image_path),
                raw=selected, conf=round(conf, 4), agree=agree, num=num,
                final=final, uncertain=uncertain,
                views=views,
            )
            if save_images:
                stem = "r%02d_c%02d_%s" % (i, j, field)
                rec_row["files"] = {
                    "crop": _save_img(crop, artifacts / (stem + "_crop.png")),
                    "red_clean": _save_img(red, artifacts / (stem + "_red.png")),
                    "tight": _save_img(tight, artifacts / (stem + "_tight.png")),
                }
            cell_cache[(i, j)] = rec_row
            if selected:
                cells[field] = {"text": selected, "num": num}

        if _production_filter(cells):
            prod_row += 1
            # 与生产 extract 的行序一致；用 grid_i+4 定位成品行（见上方说明）
            grid_to_成品[i] = 成品行_for_i

    # 回填 Golden（用重建出的行映射），并整理 records 顺序
    records = []
    for (i, j), rec_row in sorted(cell_cache.items()):
        成品行 = grid_to_成品.get(i)
        g = truth.get(成品行, {}) if 成品行 else {}
        field = rec_row["field"]
        graw = g.get("raw", {}).get(field)
        if field in TEXT_FIELDS and g.get("text"):
            gtruth = g["text"][TEXT_FIELDS.index(field)]
        else:
            gtruth = g.get("num", {}).get(field, g.get("sheet_num", {}).get(field))
        rec_row["成品行"] = 成品行
        rec_row["golden_raw"] = graw
        rec_row["golden"] = gtruth
        records.append(rec_row)

    meta = dict(
        image=str(image_path), golden=str(golden_json_path(golden)),
        versions=code_versions(scripts_dir),
        ys=[int(v) for v in ys], xs=[int(v) for v in xs],
        n_ys=len(ys), n_xs=len(xs), line_fix=[add, drop],
        rebuilt_rows=prod_row,
        grid_to_成品={str(k): v for k, v in grid_to_成品.items()},
        artifacts=str(artifacts),
    )
    return records, meta


def golden_json_path(golden):
    """golden 字典由调用方从 json 读；这里返回约定路径字符串（仅用于 meta 记录）。"""
    return "production/加硬表识别/data/golden.json"


def persist(records, meta, out_json):
    """落盘完整实验记录（JSON，含所有视图文本/置信度与产物路径）。"""
    Path(out_json).write_text(
        json.dumps({"meta": meta, "records": records}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    return out_json


def _demo():
    g = {"expect": {"text": [["订单号", "镜片", "加工"]],
                    "num": {"5": {"4": 163.5}}},
         "sheet": {"rows": [{"row": 1, "cells": {"订单编号": {"text": "订单要"}}}]}}
    idx = golden_truth_index(g)
    assert idx[5]["text"][0] == "订单号"
    assert idx[5]["num"]["新片投产"] == 163.5
    assert idx[5]["raw"]["订单编号"] == "订单要"
    print("recognition_lab truth index OK")


if __name__ == "__main__":
    _demo()
