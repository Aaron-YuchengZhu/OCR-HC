# item 59（直径识别）实现报告

> 实施人：OCR-HC 实现 worker　日期：2026-12-15　工作树：`F:/WorkSpace/镀膜加硬/OCR-HC`（master）
> 任务口径：采用**成品行 16**（实测 `1.60v-8c60` → final `1.60MR-8球60`，owner 真值同）为可拆直径行，**不是**任务书举例的行 12。表 5 新增 **￠60** 桶。

## 0. 基线（已核验）

- 冻结基线 `加硬表识别/scripts/recognize.py` SHA256 = `5ff4fdf0c84a3f3ff9dc5d4f98bc769107cfe473e87bf8d42c0d765d8f55049f`，开工前实测一致，作为起点。
- 冻结基线之上工作区原有 T2 动态列定位等改动（`git diff HEAD` 可见），未触碰、未回滚；本报告所有改动均以该 SHA256 文件为起始。

## 1. 改动清单（最小 diff，只新增不替换）

| 文件 | 改动 |
| --- | --- |
| `加硬表识别/scripts/day_rules.py` | `parse_diameter` 直径集合 `{65,70,75}` → `{60,65,70,75}`；裸两位正则前导由 `\D` 收紧为 `[^\d.]`，排除 `1.60` 的 `60` 冒充直径（关键：行 21 不误分 ￠60）；docstring 改 raw 串消除 `SyntaxWarning`；新增 2 条断言；自检计数 25→27。 |
| `加硬表识别/scripts/recognize.py` | ① `T5_DIAS` 新增 `"￠60"`（表 5 新桶）；② `build_table5_agg` 归桶正则 `(65|70|75)` → `(60|65|70|75)`，**无匹配仍归 ￠75**（旧口径不变，不给无直径行硬塞 ￠60），更新注释；③ 新增 `parse_lens_structured(raw_text)`：返回 `raw_text / refractive_index / material / base_curve / lens_type / diameter / parse_status` 七字段派生视图；④ 更新 V 列口径注释。 |
| `experiments/ocr_optimization/src/item59_regression.py` | 新增：17 行逐行回归脚本（可复跑）。 |
| `experiments/ocr_optimization/src/item59_output_readback.py` | 新增：第 4 道产出回读自检（列结构/公式/垃圾值上限）。 |

**红线未碰**：`golden/` 三表、`加硬表识别/data/golden.json`、`镜片生产检验报表字段映射规则_V1.0.md` 均 `git status` 干净、零改动。`norm_lens` / 生产 Excel 原串不改——行 16 镜片种类单元格仍逐字输出 `1.60MR-8球60`（Golden 60/60 依赖此原串）；拆分只发生在新增的结构化派生字段 `lens_type`。

### 结构化派生视图设计要点

- `raw_text` 逐字保留原文（如 `1.60v-8c60`）。
- 末尾裸两位数字拆直径的两个必要条件：① 命中 `{60,65,70,75}` 闭集（`drules.parse_diameter` 判定）；② 归一化品名确实以该数字结尾。否则留在 `lens_type`（`MR-8`、`UV400`、`1.60` 小数、行 15 `878` 等噪声均不误拆）。
- `diameter` 用 `drules.parse_diameter(raw)` 提取（带 `[^\d.]` 折射率护栏），`refractive_index` 复用 `am._norm_refr`（`1.6`→`1.60`），`material` 正则闭集 `MR-\d+`，`base_curve` 取 `非/球` 并识别 `模` 修饰。
- `parse_status`：`ok_with_diameter`（拆出直径）/ `needs_review`（原文噪声/缺语义/闭集未命中）/ `ok`。

## 2. 17 行逐行回归（唯一差异 = 行 16）

复跑：`PYTHONPATH="_pkgs;加硬表识别/scripts;experiments/ocr_optimization/src" <venv-python> experiments/ocr_optimization/src/item59_regression.py`

口径：旧品名 = `am.norm_lens(raw)`（生产原串，未改）；新品名 = `parse_lens_structured(raw)['lens_type']`。旧桶 = 原 diameter 集合对 17 行全 None → 表 5 默认 ￠75；新桶 = 结构化直径（有值）或默认 ￠75。

| 成品行 | raw_text | 旧品名 | 新品名 | 旧桶 | 新桶 | 直径 | parse_status | owner 真值 |     |
| ---: | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 5 | `1.60ve-84` | 1.60MR-8非 | 1.60MR-8非 | ￠75 | ￠75 | — | needs_review | 1.60MR-8非 |     |
| 6 | `1.67v2TOpm` | 1.67MR-10非球 | 1.67MR-10非球 | ￠75 | ￠75 | — | needs_review | 1.67MR-10非UV |     |
| 7 | `1.6om-3P` | 1.6MR-8球Plus | 1.6MR-8球Plus | ￠75 | ￠75 | — | needs_review | 1.60MR-8Plus |     |
| 8 | `1.6702Tohm` | 1.67MR-10非球 | 1.67MR-10非球 | ￠75 | ￠75 | — | needs_review | 1.67MR-10非UV |     |
| 9 | `1.60128非Plm` | 1.60MR-8非 | 1.60MR-8非 | ￠75 | ￠75 | — | needs_review | 1.60MR-8非Plus |     |
| 10 | `1.67ma-73 v4ol` | 1.67MR-7非 uv400 | 1.67MR-7非 uv400 | ￠75 | ￠75 | — | needs_review | 1.67MR-7非UV400 |     |
| 11 | `1.60级8模P` | 1.60MR-8球模Plus | 1.60MR-8球模Plus | ￠75 | ￠75 | — | ok | 1.60MR-8球模Plus |     |
| 12 | `1.6018P` | 1.60MR-8非球Plus | 1.60MR-8非球Plus | ￠75 | ￠75 | — | needs_review | 1.60MR-8非UVPlus |     |
| 13 | `1.67ma-10` | 1.67MR-10非球 | 1.67MR-10非球 | ￠75 | ￠75 | — | needs_review | 1.67MR-10非UV |     |
| 14 | `1.60m2-83duuP` | 1.60MR-8球UVPlus | 1.60MR-8球UVPlus | ￠75 | ￠75 | — | needs_review | 1.60MR-8球UVPlus |     |
| 15 | `1.60m-878` | 1.60MR-8球 | 1.60MR-8球 | ￠75 | ￠75 | — | needs_review | 1.60MR-8球 |     |
| **16** | `1.60v-8c60` | 1.60MR-8球60 | **1.60MR-8球** | ￠75 | **￠60** | **￠60** | **ok_with_diameter** | 1.60MR-8球60 |     |
| 17 | `1.60v-8m` | 1.60MR-8 | 1.60MR-8 | ￠75 | ￠75 | — | needs_review | 1.60MR-8球UV |     |
| 18 | `1.67v2—71` | 1.67MR-7非 | 1.67MR-7非 | ￠75 | ￠75 | — | needs_review | 1.67MR-7非 |     |
| 19 | `1.6m球` | 1.60MR-8球 | 1.60MR-8球 | ￠75 | ￠75 | — | ok | 1.60MR-8球 |     |
| 20 | `1.60m2-838` | 1.60MR-8球 | 1.60MR-8球 | ￠75 | ￠75 | — | needs_review | 1.60MR-8球 |     |
| 21 | `1.60` | 1.60MR-8球模 | 1.60MR-8球模 | ￠75 | ￠75 | — | needs_review | 1.60MR-8球 |     |

**结论**：全 17 行只有成品行 16 变化——品名去掉末尾 `60`（`1.60MR-8球60`→`1.60MR-8球`）、直径由默认 ￠75 变为 ￠60；其余 16 行品名与直径零变化、零误分（行 21 的 `1.60` 被 `[^\d.]` 护栏挡住，不冒充 ￠60）。行 16 结构化视图：`{"raw_text":"1.60v-8c60","refractive_index":"1.60","material":"MR-8","base_curve":"球面","lens_type":"1.60MR-8球","diameter":"￠60","parse_status":"ok_with_diameter"}`。

> 说明：`owner 真值` 列是业务语义目标（item 58 范畴），部分行与当前 `norm_lens` 输出有后缀差异；item 59 不改 norm_lens，故回归对比口径是「新旧结构化品名/直径」，而非 owner 语义真值。`needs_review` 的逐行语义确认仍属 owner 待办，不在本次范围。

## 3. 四道自检（全绿）

环境：系统 `python` 占位符不可用（Windows Store alias）；实际用 `C:\Users\Administrator\AppData\Local\venvs\ocr-hc-exp\Scripts\python.exe`，并设
`PYTHONPATH=F:/WorkSpace/镀膜加硬/OCR-HC/_pkgs;F:/WorkSpace/镀膜加硬/OCR-HC/加硬表识别/scripts`（第 4 道与回归另加 `experiments/ocr_optimization/src`）。

| # | 命令 | 结果 |
| --- | --- | --- |
| 1 | `python 加硬表识别/scripts/day_rules.py` | `day_rules 自检通过 (27 项)`（25 项原测 + 2 项 item59 新增），exit 0 |
| 2 | `python 加硬表识别/scripts/selftest_newrules.py` | `新规则端到端自检通过：派生列/排序/0.5/聚合 全部落地`，exit 0 |
| 3 | `python 加硬表识别/scripts/recognize.py --selftest` | `Golden 60/60 通过`，exit 0 |
| 4 | `python experiments/ocr_optimization/src/item59_output_readback.py` | `聚合桶键: [('￠60',), ('￠75',)]`；`第4道 产出回读通过：列结构/直径桶(￠60+￠75)/公式/垃圾值上限 全部符合`，exit 0 |

附加：`python 加硬表识别/scripts/_selftest_t3.py` → `T3 自检 4/4 通过`（算术自愈，未受影响）。

- 第 4 道构造两条日报行（一条 `1.60v-8c60` 真 ￠60，一条无直径默认 ￠75，并给分项塞垃圾值 99999），跑 `build_table5_agg`/`gen_table5` 后回读表 5 月表：D 列直径桶 = {￠60, ￠75}；表头列结构 = 班组/机号/工号/直径/镀膜投产/检验数量；F 列 `=SUM(Gn:Kn)`、E 列 `=Fn+Qn+Tn` 公式在位；所有分项数值格 ≤ `T5_CLEAN_CAP=1500`（99999 被清洗），无垃圾值残留。

## 4. 交付物与状态

- 生产改动：`加硬表识别/scripts/recognize.py`、`加硬表识别/scripts/day_rules.py`（最小 diff，见第 1 节）。
- 回归与自检脚本：`experiments/ocr_optimization/src/item59_regression.py`、`experiments/ocr_optimization/src/item59_output_readback.py`。
- `recognize.py` 新 SHA256 = `015fbc3f2d8d89bf3cfa2dae91b81a26545c5ccea5ad905b4f69d24357b35880`。
- 未改 item 59 状态，留 PD 验后收口；未碰 golden 表 / golden.json / 口径规则文档。
