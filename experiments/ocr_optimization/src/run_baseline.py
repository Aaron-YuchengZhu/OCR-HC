# -*- coding: utf-8 -*-
"""CLI：从落盘的 baseline_records.json 重算双口径指标并重写 CSV。

不重跑 OCR。两套真值：
- strict：data/golden.json 的 expect（逐字）
- norm：golden/11月加硬生产记录表.xlsx sheet27 E 组块（去连字符/空格/小写）
用法：python src/run_baseline.py
"""
import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap                      # noqa: E402

C = bootstrap()
from src import recognition_lab as lab                  # noqa: E402
from src import evaluation as ev                        # noqa: E402
from src import business_truth as bt                    # noqa: E402

VIEW_KEYS = ("view_0", "view_1", "view_2", "tight_view_0", "tight_view_1", "tight_view_2")
TEXT_FIELDS = ("订单编号", "镜片种类", "加工要求")


def view_str(view):
    return "%s(%.3f)" % (view["text"], view["conf"]) if view else ""


def write_baseline_csv(records, metrics, truth, out_csv):
    fields = ["成品行", "grid_i", "grid_j", "字段", "bbox", "source_image",
              "raw", "conf", "agree", "num", "final", "uncertain"]
    fields += ["v%d" % i for i in range(6)]
    fields += ["golden_raw", "golden", "business", "hit_strict", "hit_norm"]
    versions = metrics.get("versions", {})
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["# 基线测量时代码版本 sha256"] +
                   ["%s=%s" % (k, v) for k, v in versions.items()])
        w.writerow(["# 口径"] +
                   ["strict=与golden.json的expect逐字相等(selftest口径)",
                    "norm=vs golden/11月加硬生产记录表.xlsx sheet27 E组块(行129-145),仅去连字符+空格+小写归一",
                    "business=sheet27业务真值", "raw=cell_text选中文本",
                    "v0~v2=_views三视图", "v3~v5=紧裁后三视图",
                    "final=abbr_map规范化后", "golden=expect.text/num订正值"])
        w.writerow(fields)
        for r in records:
            hs = ev.cell_hit(r.get("final"), r.get("golden"),
                             is_num=r["field"] not in TEXT_FIELDS, mode="strict")
            hn = bt.business_hit(r.get("final"), truth.get(r["成品行"], {}), r["field"])
            views = r.get("views", {})
            row = [r.get("成品行"), r["row"], r["grid_j"], r["field"],
                   "|".join(map(str, r["bbox"])), r["source_image"],
                   r["raw"], r["conf"], r["agree"], r.get("num"),
                   r["final"], r["uncertain"]]
            row += [view_str(views.get(k)) for k in VIEW_KEYS]
            row += [r.get("golden_raw"), r.get("golden"),
                    truth.get(r["成品行"], {}).get(r["field"]),
                    "Y" if hs else ("N" if hs is False else "-"),
                    "Y" if hn else ("N" if hn is False else "-")]
            w.writerow(row)


def main():
    src = C["REPORTS"] / "baseline_records.json"
    if not src.exists():
        print("missing", src, "—— 先跑一次 OCR 落盘", file=sys.stderr)
        sys.exit(1)
    d = json.loads(src.read_text(encoding="utf-8"))
    records, meta = d["records"], d["meta"]
    xlsx = C["ROOT"] / "data" / "reference" / "golden" / "11月加硬生产记录表.xlsx"
    truth = bt.load_business_truth(xlsx)
    metrics, row_status = ev.evaluate(records, business_truth=truth)
    metrics["versions"] = meta["versions"]
    metrics["meta"] = meta
    metrics["business_source"] = str(xlsx)
    metrics["elapsed_sec"] = 0

    (C["REPORTS"] / "baseline_metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    write_baseline_csv(records, metrics, truth, C["REPORTS"] / "baseline.csv")

    s, n = metrics["strict"], metrics["norm"]
    cls = metrics["classification"]["counts"]
    print("RECOMPUTED from persisted records (no OCR rerun) cells=%d versions=%s" %
          (len(records), meta["versions"]))
    print("STRICT(vs golden.json) total=%d hit=%d acc=%.4f CER=%.4f(%d/%d) full_rows=%d/%d rate=%.4f" %
          (s["total"], s["hit"], s["accuracy"], s["cer"], s["cer_dist"], s["cer_len"],
           s["full_rows"], s["rows"], s["full_row_rate"]))
    print("NORM(vs sheet27 xlsx)  total=%d hit=%d acc=%.4f CER=%.4f(%d/%d) full_rows=%d/%d rate=%.4f" %
          (n["total"], n["hit"], n["accuracy"], n["cer"], n["cer_dist"], n["cer_len"],
           n["full_rows"], n["rows"], n["full_row_rate"]))
    print("BUSINESS MISS CLASSIFICATION:", cls)
    print("PER-FIELD strict:", json.dumps(s["per_field"], ensure_ascii=False))
    print("PER-FIELD norm:  ", json.dumps(n["per_field"], ensure_ascii=False))


if __name__ == "__main__":
    main()
