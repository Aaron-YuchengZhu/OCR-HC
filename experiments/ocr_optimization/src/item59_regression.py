# -*- coding: utf-8 -*-
"""item59: 17 行逐行回归（raw_text 取自 baseline_records.json 镜片种类 raw）。

只新增、不替换：basline lens_type = am.norm_lens(raw)（生产口径，未改），
new lens_type = recognize.parse_lens_structured(raw)['lens_type']。
旧直径桶：原 parse_diameter 集合 {65,70,75} 对 17 行全 None → 表5 默认 ￠75。
新直径桶：structured.diameter（有值）或默认 ￠75。

期望：只有成品行16 lens_type 去掉末尾 60 且直径 ￠60；其余 16 行 lens_type 原样、直径无 ￠60。
"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8")
ROOT = r"F:/WorkSpace/镀膜加硬/OCR-HC"
sys.path.insert(0, os.path.join(ROOT, "_pkgs"))
sys.path.insert(0, os.path.join(ROOT, "production", "加硬表识别", "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import abbr_map as am
import recognize as r
from owner_truth import OWNER_LENS_TRUTH

recs = json.load(open(os.path.join(ROOT, "experiments", "ocr_optimization",
                                   "reports", "baseline_records.json"), encoding="utf-8"))
g2f = recs["meta"]["grid_to_成品"]
rows = {}
for rec in recs["records"]:
    rows.setdefault(rec["row"], {})[rec["field"]] = rec.get("raw")

old_diameter_set = ("65", "70", "75")
def old_diameter_bucket(raw):
    import re
    joined = " ".join(str(t or "") for t in (raw,) if t)
    m = re.search(r"[￠φΦø直径]\s*(65|70|75)", joined)
    if not m:
        m = re.search(r"(?:^|\D)(65|70|75)\s*$", joined)
    return "￠" + m.group(1) if m else "￠75"   # 表5 无匹配归 ￠75

header = ("成品行 | raw_text | 旧品名(norm_lens) | 新品名(structured) | "
          "旧桶 | 新桶 | 直径结构化 | parse_status | owner真值")
print(header)
print("-" * len(header))
diffs = []
for gr in sorted(rows):
    fr = g2f[str(gr)]
    raw = rows[gr].get("镜片种类")
    old_lens = am.norm_lens(raw)[0]
    s = r.parse_lens_structured(raw)
    new_lens = s["lens_type"]
    old_bucket = old_diameter_bucket(raw)
    new_bucket = s["diameter"] or "￠75"
    if new_lens != old_lens or new_bucket != old_bucket:
        diffs.append((fr, old_lens, new_lens, old_bucket, new_bucket))
    print(f"{fr:>3} | {raw!r} | {old_lens} | {new_lens} | {old_bucket} | {new_bucket} "
          f"| {s['diameter'] or '—'} | {s['parse_status']} | {OWNER_LENS_TRUTH[fr]}")

print("\n=== 差异行 ===")
for d in diffs:
    print(d)
assert len(diffs) == 1, "期望只有行16变化，实际差异行数=%d" % len(diffs)
fr, old_lens, new_lens, ob, nb = diffs[0]
assert fr == 16 and new_lens == "1.60MR-8球" and old_lens == "1.60MR-8球60", diffs
assert nb == "￠60" and ob == "￠75", diffs
# 行16 结构化字段细查（grid row 由 g2f 反查，不硬编码）
grid_of_16 = int([g for g, f in g2f.items() if str(f) == "16"][0])
raw16 = rows[grid_of_16].get("镜片种类")
s16 = r.parse_lens_structured(raw16)
assert s16["raw_text"] == "1.60v-8c60", s16
assert s16["refractive_index"] == "1.60" and s16["material"] == "MR-8", s16
assert s16["base_curve"] == "球面" and s16["diameter"] == "￠60", s16
assert s16["parse_status"] == "ok_with_diameter", s16
print("\n行16 结构化视图:", json.dumps(s16, ensure_ascii=False))
print("17 行回归通过：只有行16 变 ￠60 且品名去掉末尾60；其余16行零变化。")
