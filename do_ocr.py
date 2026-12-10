# -*- coding: utf-8 -*-
"""跑全量 OCR，dump 结构化数据到 all_data.json（成品表生成器的数据底座）。"""
import sys, os, glob, json
sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "_pkgs"))

import numpy as np
import hard_check as hc
import daily_review as dr
import field_match as fm

SRC = os.environ.get("OCR_SRC") or os.path.join(ROOT, "源素材", "手写生产表")
DATA_OUT = os.environ.get("OCR_DATA") or os.path.join(ROOT, "all_data.json")


def jdefault(o):
    if isinstance(o, np.floating):
        return float(o)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return str(o)


def main():
    hard = sorted(glob.glob(os.path.join(SRC, "加硬生产记录表", "*.jpg")))
    daily = sorted(glob.glob(os.path.join(SRC, "检验日报表", "*.jpg")))
    summary = sorted(glob.glob(os.path.join(SRC, "检验日报表汇总版", "*.jpg")))

    rec = hc.load_rec()
    cats = hc.load_abbr()
    from rapidocr import RapidOCR
    page_det = RapidOCR(params={"Global.log_level": "error"})

    # 本批 33 张「检验日报表」全是单机单班表（第二类），汇总版仅作版式参考。
    # 网格漏检竖线会触发 detect_kind 误判成汇总版 A 类，导致列映射全错——强制 B。
    dr.detect_kind = lambda ys, xs: "B"

    out = {"hard": [], "daily": [], "summary": [os.path.basename(f) for f in summary]}

    for f in hard:
        img = hc.imread_u(f)
        hr = page_det(img[:img.shape[0] // 8])
        hdr_text = " ".join(hr.txts) if hr else ""
        hdr = fm.match_header(hdr_text)
        d = hc.extract(f, rec, cats)
        if "rows" in d:
            d["checks"] = hc.check_arithmetic(d["rows"])
        d["header_text"] = hdr_text
        d["header"] = {k: {"v": v[0], "conf": v[1]} for k, v in hdr.items()}
        d["file"] = os.path.basename(f)
        out["hard"].append(d)
        print("hard %s rows=%d hdr=%s" % (d["file"], len(d.get("rows", [])), hdr_text[:60]), flush=True)

    for f in daily:
        d = dr.extract(f, rec)
        if "rows" in d:
            d["checks"] = dr.check(d["rows"], d["kind"])
        d["file"] = os.path.basename(f)
        out["daily"].append(d)
        print("daily %s kind=%s rows=%d" % (d["file"], d.get("kind"), len(d.get("rows", []))), flush=True)

    with open(DATA_OUT, "w", encoding="utf-8") as fp:
        json.dump(out, fp, ensure_ascii=False, default=jdefault, indent=1)
    print("DONE -> %s" % DATA_OUT, flush=True)


if __name__ == "__main__":
    main()
