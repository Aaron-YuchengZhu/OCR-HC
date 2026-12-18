# -*- coding: utf-8 -*-
"""从落盘的 baseline_records.json 生成三个报告：
comparison.csv / error_analysis.csv / experiment_report.md。

两套真值并列：
- strict = 对 data/golden.json 的 expect 逐字（selftest 口径）
- norm   = 对 golden/11月加硬生产记录表.xlsx sheet27 E组块，仅去连字符+空格+小写
另把业务 miss 分成 占位符等价 / 口径分歧 / 真错 三类。
"""
import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap                       # noqa: E402

C = bootstrap()
from src import evaluation as ev                         # noqa: E402
from src import business_truth as bt                     # noqa: E402

REP, RAW = C["REPORTS"], C["REPORTS"] / "baseline_records.json"
d = json.loads(RAW.read_text(encoding="utf-8"))
xlsx = C["ROOT"] / "data" / "reference" / "golden" / "11月加硬生产记录表.xlsx"
# truth = sheet27 业务真值 + owner 2026-12-14 逐行镜片种类覆盖（最高优先级）
truth = bt.load_business_truth(xlsx)
# 含 owner 覆盖的镜片种类，与 golden.json 文本不一致度统计需用「未覆盖的原始 sheet27」，
# 否则会把 owner 新写法误算成 golden.json 的口径问题。
raw_business = bt.load_business_truth(xlsx, apply_owner_overlay=False)
metrics, row_status = ev.evaluate(d["records"], business_truth=truth)
meta, versions = d["meta"], d["meta"]["versions"]
S, N = metrics["strict"], metrics["norm"]
CLS = metrics["classification"]
TEXT_FIELDS = ("订单编号", "镜片种类", "加工要求")

CALIBER_NOTE = (
    "strict=逐字匹配(与golden.json的expect相等,即recognize.py --selftest口径); "
    "norm=vs golden/11月加硬生产记录表.xlsx sheet27 E组块(行129-145),"
    "比较前仅去连字符+去空格+大小写归一(无语义替换/不同义词合并)"
)

# ---------- comparison.csv ----------
with open(REP / "comparison.csv", "w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(["# 各预处理/识别策略横向对照；阶段一只填基线 A；指标并列 strict(golden.json)/norm(sheet27 xlsx) 两套"])
    w.writerow(["# 口径", CALIBER_NOTE])
    w.writerow(["# 代码版本 sha256"] + ["%s=%s" % (k, v) for k, v in versions.items()])
    w.writerow(["variant", "strategy",
                "total_strict", "hit_strict", "accuracy_strict", "cer_strict", "full_rows_strict", "full_row_rate_strict",
                "total_norm", "hit_norm", "accuracy_norm", "cer_norm", "full_rows_norm", "full_row_rate_norm",
                "note"])
    w.writerow(["A", "生产基线(original->cell_text->abbr_map)",
                S["total"], S["hit"], S["accuracy"], S["cer"], S["full_rows"], S["full_row_rate"],
                N["total"], N["hit"], N["accuracy"], N["cer"], N["full_rows"], N["full_row_rate"],
                "strict 分母=golden.json有值格; norm 分母=sheet27业务表非空格; sha256见上"])
    for name in "BCDEFG":
        w.writerow([name, "", "", "", "", "", "", "", "", "", "", "", "", "", "待第二阶段填充"])

# ---------- error_analysis.csv：三方对照 + 分类 ----------
errs = []
for r in d["records"]:
    g = r.get("golden")
    row = r["成品行"]
    t = truth.get(row, {}).get(r["field"]) if row else None
    hs = ev.cell_hit(r.get("final"), g, is_num=r["field"] not in TEXT_FIELDS, mode="strict")
    hn = bt.business_hit(r.get("final"), truth.get(row, {}), r["field"])
    if hn is False or hs is False:
        views = r.get("views", {})
        seen = sorted({("%s:%s(%.3f)" % (k, v["text"], v["conf"]))
                       for k, v in views.items() if v and v.get("text")})
        # 分类（仅业务 miss）
        kind = ""
        if hn is False:
            for k, items in CLS["items"].items():
                if any(it["row"] == row and it["field"] == r["field"] for it in items):
                    kind = {"placeholder": "占位符等价(双方均为订单号/订单要)",
                            "caliber_diff": "规范值口径分歧(golden.json与业务表写法不同)",
                            "real_error": "真错(识别错或golden.json漏纠)"}[k]
        errs.append({
            "成品行": row, "字段": r["field"], "grid_i": r["row"], "grid_j": r["grid_j"],
            "bbox": "|".join(map(str, r["bbox"])),
            "raw": r["raw"], "raw_conf": r["conf"], "agree": r["agree"],
            "final": r["final"], "golden": g, "business_xlsx": t,
            "view_texts": " || ".join(seen),
            "hit_strict": "Y" if hs else ("N" if hs is False else "-"),
            "hit_norm": "Y" if hn else ("N" if hn is False else "-"),
            "error_type": kind,
            "files": json.dumps(r.get("files", {}), ensure_ascii=False),
        })

cols = ["成品行", "字段", "grid_i", "grid_j", "bbox", "raw", "raw_conf", "agree",
        "final", "golden", "business_xlsx", "view_texts",
        "hit_strict", "hit_norm", "error_type", "files"]
with open(REP / "error_analysis.csv", "w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(["# 口径", CALIBER_NOTE])
    w = csv.DictWriter(f, fieldnames=cols)
    w.writeheader()
    for e in errs:
        w.writerow(e)

# ---------- golden.json vs sheet27 文本不一致统计 ----------
tot_txt = diff_strict = diff_norm = 0
examples = []
for r in d["records"]:
    f, row = r["field"], r["成品行"]
    if f not in TEXT_FIELDS:
        continue
    g = r.get("golden")
    t = raw_business.get(row, {}).get(f) if row else None
    if g is None or t is None:
        continue
    tot_txt += 1
    if str(g) != str(t):
        diff_strict += 1
    if bt.norm_compare(g) != bt.norm_compare(t):
        diff_norm += 1
        if len(examples) < 8:
            examples.append((row, f, str(g), str(t)))

# ---------- owner 17 行覆盖对镜片种类的影响 ----------
lens_finals = {r["成品行"]: r.get("final") for r in d["records"] if r["field"] == "镜片种类"}
lens_hit_before = sum(bt.business_hit(lens_finals.get(row), raw_business.get(row, {}), "镜片种类") is True
                      for row in range(5, 22))
lens_hit_after = N["per_field"]["镜片种类"]["hit"]
lens_new_rows = [row for row in range(5, 22)
                 if bt.business_hit(lens_finals.get(row), truth.get(row, {}), "镜片种类") is True
                 and bt.business_hit(lens_finals.get(row), raw_business.get(row, {}), "镜片种类") is not True]
# 覆盖前（原始 sheet27）整场业务口径 CER，用于前后对比，全部由真实记录重算
_pre_dist = _pre_len = 0
for row in range(5, 22):
    t = raw_business.get(row, {}).get("镜片种类")
    if t is not None:
        _pre_dist += ev.edit_distance(bt.norm_compare(lens_finals.get(row)), bt.norm_compare(t))
        _pre_len += len(bt.norm_compare(t))
lens_cer_before = "%d/%d" % (_pre_dist, _pre_len)

# ---------- experiment_report.md ----------
lines = [
    "# OCR-HC 基线实验报告（A 生产路线，四条口径 + owner 逐行真值）",
    "",
    "## 核心结论（owner 必读）",
    "",
    "**97.06%% 是对 `data/golden.json` 的分数，不是对业务真值的分数。** "
    "对业务真值（`golden/11月加硬生产记录表.xlsx` sheet27 E 组块 + owner 2026-12-14 逐行覆盖）的准确率是 "
    "**%d/%d = %.1f%%**（含占位符等价约 %.1f%%），整行完全正确 **%d/%d**。"
    % (N["hit"], N["total"], 100 * N["accuracy"],
       100 * (N["hit"] + CLS["counts"]["placeholder"]) / N["total"],
       N["full_rows"], N["rows"]),
    "",
    "并且 `data/golden.json` 作为 ground truth **不可靠**：它的 `expect.text` 与业务表 sheet27 在 "
    "%d 个文本格中有 %d 格逐字不一致（归一后仍有 %d 格不一致），包括语义都不同的"
    "「1.67MR-10非球 vs 1.67MR-10非UV++」、写法不同的「防雾膜PSH-HT vs PSHHT 防滑膜」、"
    "占位符两种写法「订单号 vs 订单要」。**不能只拿 strict 数字下结论。**"
    % (tot_txt, diff_strict, diff_norm),
    "",
    "## 基线可信度（`data/golden.json` 不可靠）",
    "",
    "- `data/golden.json` 是只读红线，本轮不动它；但它不是可靠的 ground truth。",
    "- 实测：对 1127 夜班 17 行 × 3 个文本列 = %d 格，`expect.text` 与业务表 sheet27 逐字比对有 **%d 格不一致**，"
    "归一（去连字符+空格+小写）后仍有 **%d 格不一致**。"
    % (tot_txt, diff_strict, diff_norm),
    "- 典型不一致（成品行 / 字段 / golden.json / 业务 xlsx）：",
    "",
    "| 成品行 | 字段 | golden.json | 业务 sheet27 |",
    "| ---: | --- | --- | --- |",
]
for row, f, g, t in examples:
    lines.append("| %d | %s | `%s` | `%s` |" % (row, f, g, t))
lines += [
    "",
    "- **最危险的是 `golden.json` 自身漏纠**：成品行 6「新片投产」业务真值 `70.5`，"
    "golden.json 记为 `7005`（小数点位错、差 100 倍）；strict 口径判为命中，对业务表却是真错。"
    "这说明 strict 99/102 掩盖了真实错误。",
    "- 结论：本实验后续必须以业务表 sheet27 为真值衡量优化效果；`golden.json` 仅用于对齐生产 selftest 口径，"
    "不能作为唯一准确率依据。",
    "",
    "## 评价口径（本轮按 owner 拍板更新）",
    "",
    "**核心原则：以业务表为准，golden.json 不再作为主真值**（golden.json 只读，不重建）。",
    "",
    "- **strict（严格）**：识别结果与 `data/golden.json` 的 `expect` 逐字相等，即 "
    "`recognize.py --selftest` 的比对口径；文本逐字、数字 `|差| < 0.01`。仅用于对齐生产 selftest。",
    "- **norm（归一 = 业务口径）**：真值取自 `golden/11月加硬生产记录表.xlsx` 的 `sheet27` "
    "（11/27 夜班 E 组块，行 129..145）+ owner 逐行覆盖，比较前**仅做**「去连字符 + 去空格 + 大小写归一」，"
    "**不做任何语义替换、不做同义词合并、不把 PSHHT 映射成 PSH-HT**。",
    "- 分母：strict = golden.json 有值格；norm = 业务表该格非空。两者不同（102 vs 101）。",
    "",
    "owner 拍板的四条口径（item 58，直接采纳）：",
    "",
    "1. **A 占位符**：「订单要」是手写与业务表真实写法，golden.json 的「订单号」是第一版猜测；算等价，业务表为准。",
    "2. **B 膜系**：`PEM/PEMI`、`PSH/PSHHT`、`SH/SHHT` 各组含义相同、写法按业务表；"
    "但「防雾膜」与「防滑膜」是两种不同膜系，冲突以业务表为准。",
    "3. **C 镜片种类**：「非」是「非球」的手写简写；业务表多出的 `PLUS`/`UV++` 是工人专门补写、不是录错，以业务表为准。",
    "4. **D 形近冲突**：以业务表为主。",
    "",
    "**本轮新增：owner 2026-12-14 逐行标注 1127 夜班 17 行「镜片种类」真值，最高优先级覆盖 sheet27**"
    "（`src/owner_truth.py`，按成品行 5..21 抄录）。行 16 `1.60MR-8球60` 按 owner 逐字转录照抄"
    "（末尾 `60` 语义是直径，另开 item 59 处理），本轮不改写。",
    "",
    "- 业务表 sheet27 结构（已核实）：",
    "",
    "```python",
    "# src/business_truth.py",
    "SHEET = '27'",
    "ROW_START, ROW_END = 129, 145        # E 组块 17 行；成品行 r -> 行 r+124",
    "FIELD_COL = {",
    "    '订单编号': 'B', '镜片种类': 'C', '加工要求': 'E',",
    "    '新片投产': 'F', '返工投产': 'G', '旋涂': 'J', '打底': 'K',",
    "    '加硬合格': 'M', '垃圾点': 'O', '加硬报废': 'Q', '返工退膜': 'R',",
    "    '留片': 'S', '送一部事检不良': 'T',",
    "}",
    "def norm_compare(s):",
    "    return re.sub(r'[-\\s]', '', str(s if s is not None else '')).lower()",
    "```",
    "",
    "## 基线代码版本（T2 并发提醒）",
    "",
    "基线测量时生产代码 sha256（若发现变化，必须重测）：",
    "",
    "| 文件 | sha256 |",
    "| --- | --- |",
]
for k, v in versions.items():
    lines.append("| `%s` | `%s` |" % (k, v))
lines += [
    "",
    "本阶段只读 `production/加硬表识别/`，未写入生产代码；另一 worker 的 T2 动态列定位改动不在本基线内。",
    "",
    "## Golden 行对应（已核实）",
    "",
    "- `expect.text` 17 行 = 成品行 5..21 = `sheet.row` k=1..17 = 图中前 17 条数据行（grid_i 1..17）。逐行对上，无错位。",
    "- 业务 sheet27 E 组块行 129..145 同样对应成品行 5..21（行号 = 成品行 + 124）。",
    "- `expect.num` 5 处订正值按成品行号 + 1-based 列号覆盖 `sheet.rows[].cells[].num`；其余数字格真值取 sheet。",
    "- 网格：25 根横线 / 15 根竖线，`fix_lines` add=0 drop=0；14 列 × 17 行 = 238 格。",
    "",
    "## 基线指标（A 生产路线，strict / norm 并列）",
    "",
    "| 指标 | strict（vs golden.json 逐字） | norm（vs sheet27 + owner 覆盖，业务口径归一） |",
    "| --- | ---: | ---: |",
    "| 有真值的格子数 | %d | %d |" % (S["total"], N["total"]),
    "| 命中格子数 | %d | %d |" % (S["hit"], N["hit"]),
    "| 总体准确率 | %.4f (%.2f%%) | %.4f (%.2f%%) |" % (
        S["accuracy"], 100 * S["accuracy"], N["accuracy"], 100 * N["accuracy"]),
    "| CER（编辑距离/字符数） | %.4f (%d/%d) | %.4f (%d/%d) |" % (
        S["cer"], S["cer_dist"], S["cer_len"], N["cer"], N["cer_dist"], N["cer_len"]),
    "| 整行完全正确率 | %.4f (%d/%d 行) | %.4f (%d/%d 行) |" % (
        S["full_row_rate"], S["full_rows"], S["rows"],
        N["full_row_rate"], N["full_rows"], N["rows"]),
    "",
    "norm 的 %d 个 miss 分类（分母 %d）：" % (N["total"] - N["hit"], N["total"]),
    "",
    "| 分类 | 格数 | 说明 |",
    "| --- | ---: | --- |",
    "| 对业务口径命中 | %d | — |" % N["hit"],
    "| 占位符等价（订单号/订单要） | %d | 双方都是占位符，业务表无实际订单号 |" % CLS["counts"]["placeholder"],
    "| 规范值口径分歧 | %d | OCR 与 golden.json 一致、但与业务表写法不同 |" % CLS["counts"]["caliber_diff"],
    "| **真错（识别错或 golden.json 漏纠）** | **%d** | 见下表 |" % CLS["counts"]["real_error"],
    "",
    "各字段准确率（strict / norm 并列）：",
    "",
    "| 字段 | 有Golden | 命中 strict | 准确率 strict | 有业务值 | 命中 norm | 准确率 norm |",
    "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
]
pf_s, pf_n = S["per_field"], N["per_field"]
for k in list(pf_s) + [k for k in pf_n if k not in pf_s]:
    s = pf_s.get(k, {"total": 0, "hit": 0, "accuracy": 0.0})
    n = pf_n.get(k, {"total": 0, "hit": 0, "accuracy": 0.0})
    lines.append("| %s | %d | %d | %.4f | %d | %d | %.4f |" % (
        k, s["total"], s["hit"], s["accuracy"], n["total"], n["hit"], n["accuracy"]))

lines += [
    "",
    "## owner 17 行覆盖对「镜片种类」字段的影响（覆盖前 vs 覆盖后）",
    "",
    "owner 2026-12-14 逐行标注以最高优先级覆盖 sheet27 的「镜片种类」真值。"
    "下表为本轮覆盖前后命中数（分母 17 行，norm 归一口径）：",
    "",
    "| 口径 | 真值来源 | 镜片种类命中数 | 命中率 |",
    "| --- | --- | ---: | ---: |",
    "| 覆盖前 | sheet27 原始 C 列 | %d/17 | %.4f |" % (lens_hit_before, lens_hit_before / 17),
    "| 覆盖后 | sheet27 + owner 逐行标注 | %d/17 | %.4f |" % (lens_hit_after, lens_hit_after / 17),
    "",
    "覆盖后新增命中的成品行：%s（共 %d 行）。"
    % (("、".join(str(r) for r in lens_new_rows) if lens_new_rows else "无"), len(lens_new_rows)),
    "逐行差异说明：行 10 OCR `1.67MR-7非 uv400` 对 owner `1.67MR-7非UV400`（原 sheet27 为 `1.67MR-7非UV406`）；"
    "行 16 OCR `1.60MR-8球60` 对 owner `1.60MR-8球60`（原 sheet27 无末尾 `60`）。其余 15 行命中状态不变。",
    "该覆盖同时使镜片种类字段 CER（仅该字段，编辑距离/字符数）由覆盖前 %s 变为覆盖后 %d/%d。"
    % (lens_cer_before, sum(ev.edit_distance(bt.norm_compare(lens_finals.get(r)), bt.norm_compare(truth.get(r, {}).get("镜片种类")))
                            for r in range(5, 22)),
       sum(len(bt.norm_compare(truth.get(r, {}).get("镜片种类"))) for r in range(5, 22))),
    "",
    "## 真错（对业务真值，如实列全）",
    "",
    "| 成品行 | 字段 | OCR final | 业务真值 | golden.json | 类型 |",
    "| ---: | --- | --- | --- | --- | --- |",
]
for it in CLS["items"]["real_error"]:
    lines.append("| %d | %s | `%s` | `%s` | `%s` | %s |" % (
        it["row"], it["field"], it["final"], it["business"], it["golden"],
        "小数点位错/golden.json漏纠" if it["field"] not in TEXT_FIELDS else "识别错"))
lines += [
    "",
    "1. **成品行 6 新片投产**：OCR `7005`，业务真值 `70.5`，golden.json 也记 `7005` → strict 判命中，"
    "**strict 看不见这个 100 倍错误**。",
    "2. **成品行 7 新片投产**：OCR `16.5`，业务真值 `163.5`（golden.json 记 163.5），数字漏字，已识别。",
    "3. **成品行 12 订单编号**：OCR `ZW-480`，业务真值 `EW-480`，形近字（手写 E 识成 Z），6 视图一致，已识别。",
    "4. **成品行 21 镜片种类**：OCR `1.60MR-8球模`，业务真值 `1.60MR-8球`，词典过度扩张（多一个「模」），已识别。",
    "",
    "整行对业务口径完全正确 %d/%d：除上述 %d 个真错行，其余行也因占位符/规范值口径分歧（如订单号 vs 订单要、"
    "PSHHT vs PEM/PEMI 等写法）而不算整行命中。"
    % (N["full_rows"], N["rows"], CLS["counts"]["real_error"]),
    "",
    "## 下一步最值得做的一项",
    "",
    "**四条口径已按 owner 拍板纳入业务真值（本轮新基线），下一步处理 item 59：镜片种类行 16 末尾 `60` 是直径、"
    "需从「镜片种类」字段拆出单独列，当前按 owner 逐字保留 `1.60MR-8球60`。**",
    "理由：纳入 owner 17 行覆盖后，norm 命中 %d/%d、口径分歧仍有 %d 格、占位符 %d 格，"
    "真实识别错仅 %d 格。golden.json 自身还漏纠了成品行 6 的 100 倍错误，继续优化对 golden.json 的 strict 分数无意义。"
    "后续 A~G 预处理对照应以本业务口径基线为参照。"
    % (N["hit"], N["total"], CLS["counts"]["caliber_diff"],
       CLS["counts"]["placeholder"], CLS["counts"]["real_error"]),
    "",
    "## 环境与复现",
    "",
    "- kernel: `ocr-hc-exp`（`Python (ocr-hc-exp)`），解释器 `C:\\Users\\Administrator\\AppData\\Local\\venvs\\ocr-hc-exp\\Scripts\\python.exe`。",
    "- `experiments/ocr_optimization/kernel_setup.py::bootstrap()` 设置 `DSH_OCR_PKGS=<项目>/_pkgs` 并插入 `sys.path`；模型仍用 `_pkgs/rapidocr/models/PP-OCRv6_rec_small.onnx`，未复制。",
    "- 重算指标（不重跑 OCR）：`python src/run_baseline.py`，从 `reports/baseline_records.json` + 业务 xlsx 重算。",
    "- Notebook 执行：`python notebooks/run_notebooks.py`（受限沙箱下用 nbclient + 真实 kernel；见 README）。",
    "",
    "## 产物清单",
    "",
    "- `reports/baseline.csv`：每格一行（238 行），含 raw、6 视图、final、golden.json、业务 sheet27 真值、"
    "hit_strict/hit_norm；首两行为 sha256 与双口径注释。",
    "- `reports/baseline_records.json`：完整逐格记录（bbox、切分坐标、crop/tight/red 路径、全部视图），538KB。",
    "- `reports/baseline_metrics.json`：strict/norm 两套指标、三分类、网格元信息。",
    "- `reports/comparison.csv`：A~G 表头 + 基线 A 行（strict/norm 并列），后续阶段填充。",
    "- `reports/error_analysis.csv`：三方对照（OCR/golden.json/业务 xlsx）+ 分类。",
    "- `src/business_truth.py`：sheet27 业务真值加载 + owner 逐行覆盖（行 129..145、列映射、归一函数，含自检）。",
    "- `src/owner_truth.py`：owner 2026-12-14 逐行标注的 17 行镜片种类真值常量（最高优先级覆盖层）。",
    "- `data/artifacts/`：逐格 crop/tight/red PNG（不进 Git）。",
]
(REP / "experiment_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

print("reports written; errors=%d strict_acc=%.4f norm_acc=%.4f cls=%s" %
      (len(errs), S["accuracy"], N["accuracy"], CLS["counts"]))
