# -*- coding: utf-8 -*-
"""任务二：B~G 六法预处理对照（独立跑、不叠加）。

从 baseline_records.json 取 238 格 crop 路径，对每格分别跑 PA_B..PA_G，
保存变体 PNG 与原始 OCR 文本/置信度，再走生产下游（parse_number / norm_text_cell）
得到 final，与业务真值 + 基线 hit_norm 对照，统计：
  ① 4 个真错是否纠对；② 原本正确的格有多少被弄坏。
不重跑基线、不改生产代码；结果落盘 reports/preprocessing_raw.json。
"""
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap  # noqa: E402

C = bootstrap()
import cv2  # noqa: E402
import numpy as np  # noqa: E402

import recognize as R  # noqa: E402
from src import pa_variants as PV  # noqa: E402
from src import business_truth as BT  # noqa: E402

TEXT_FIELDS = ("订单编号", "镜片种类", "加工要求")
ERROR_TARGETS = {(6, "新片投产"), (7, "新片投产"), (12, "订单编号"), (21, "镜片种类")}
VAR_NAMES = list(PV.PA_VARIANTS.keys())


def imread(path):
    """Windows OpenCV 5.x 不能 imread 中文路径，用 imdecode。"""
    return cv2.imdecode(np.frombuffer(Path(path).read_bytes(), np.uint8),
                        cv2.IMREAD_COLOR)


def imsave(arr, path):
    cv2.imencode(".png", arr)[1].tofile(str(path))


def best_ocr(rec, img):
    res = rec(img)
    txts, scores = getattr(res, "txts", None), getattr(res, "scores", None)
    if not txts:
        return "", 0.0
    i = int(np.argmax(scores))
    return str(txts[i]), float(scores[i])


def downstream(field, raw):
    """与生产一致：数字列 parse_number；文本列 norm_text_cell -> final。"""
    if field in TEXT_FIELDS:
        v, uncertain = R.norm_text_cell(field, {"text": raw or ""})
        return v, bool(uncertain)
    return R.parse_number(raw), False


def main():
    t0 = time.time()
    art = Path(C["ARTIFACTS"])
    var_dir = art / "pa_variants"
    var_dir.mkdir(parents=True, exist_ok=True)
    d = json.loads((C["REPORTS"] / "baseline_records.json").read_text(encoding="utf-8"))
    records = d["records"]
    xlsx = C["ROOT"] / "data" / "reference" / "golden" / "11月加硬生产记录表.xlsx"
    truth = BT.load_business_truth(xlsx)
    rec = R.load_rec()

    out = []
    for n, r in enumerate(records, 1):
        crop_path = r.get("files", {}).get("crop")
        if not crop_path or r.get("成品行") is None:
            continue
        base = imread(crop_path)
        field = r["field"]
        row = r["成品行"]
        bus = truth.get(row, {}).get(field)
        base_hit = BT.business_hit(r.get("final"), truth.get(row, {}), field)
        stem = "r%02d_c%02d_%s" % (r["row"], r["grid_j"], field)
        cell = {"成品行": row, "grid_i": r["row"], "grid_j": r["grid_j"],
                "field": field, "baseline_final": r.get("final"),
                "baseline_hit": base_hit, "business": bus,
                "baseline_raw": r.get("raw"), "variants": {}}
        for vname in VAR_NAMES:
            vimg = PV.apply(vname, base)
            vpath = var_dir / ("%s_%s.png" % (stem, vname))
            imsave(vimg, vpath)
            raw, conf = best_ocr(rec, vimg)
            final, uncertain = downstream(field, raw)
            hit = BT.business_hit(final, truth.get(row, {}), field)
            cell["variants"][vname] = {
                "image": str(vpath), "raw": raw, "conf": round(conf, 4),
                "final": final, "uncertain": uncertain, "hit": hit,
            }
        out.append(cell)
        if n % 40 == 0:
            print("processed %d cells in %.1fs" % (n, time.time() - t0), flush=True)

    payload = {
        "meta": {
            "n_cells": len(out), "variants": VAR_NAMES,
            "mapping": PV.PA_TO_ROUND1,
            "elapsed_sec": round(time.time() - t0, 1),
            "note": "每格 crop 独立跑 PA_B..PA_G，原始 OCR 取单次最好的文本/置信度；"
                    "再走生产 parse_number/norm_text_cell 得 final 与业务真值对照。",
        },
        "cells": out,
    }
    (C["REPORTS"] / "preprocessing_raw.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("DONE cells=%d variants=%d elapsed=%.1fs -> reports/preprocessing_raw.json" %
          (len(out), len(VAR_NAMES), time.time() - t0), flush=True)


if __name__ == "__main__":
    main()
