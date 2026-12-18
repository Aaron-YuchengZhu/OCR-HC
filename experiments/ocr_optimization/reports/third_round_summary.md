# OCR-HC 第三轮优化实验 · 业务约束驱动的字段解析 — 汇总报告

> 口径：只读 `reports/baseline_records.json` + `reports/baseline.csv`，**全程未调用 run_baseline.py / 任何生产 OCR**。真值 = `business_truth.load_business_truth`（业务表 sheet27 + owner 17 行覆盖层）。101 格 = 238 格中有业务真值的格。低于 owner 决定的迁移门槛：本轮**不自动合并生产**。

## 一、交付清单

- 六个策略模块（`src/field_strategies/`）：`quantity_inference.py`、`quantity_validation.py`、`order_match.py`、`lens_parser.py`、`process_match.py`、`dispatcher.py` + `__init__.py`。
- 三个执行脚本（`src/`）：`run_third_round.py`、`evaluate_third_round.py`、`run_second_image.py`。
- Notebook：`notebooks/third_round_analysis.ipynb`（12 cells，真实 kernel 跑通，errors=0）。
- 六报告：本报告 + `third_round_comparison.csv`、`quantity_candidate_analysis.csv`、`field_strategy_results.csv`、`false_correction_analysis.csv`、`second_image_candidate_review.csv`。
- 产物：`data/artifacts/third_round/results_1127.json`、`evaluation_1127.json`。
- 逐步检查点：`reports/third_round_progress.md`（Step 2–9 每步一段，含三脚本 SHA 复查）。

- [ ] 二、101 格回归数字（业务真值口径）
  
  | 口径 | 基线命中 | 策略命中 | 新增 | 误纠 | 误纠率 | 推荐自动采用 | 复核 | 未解析 |
  | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
  | 独立 | 66/101 | 73/101 | 7 | 0 | 0 | 8 | 24 | 0 |
  | 组合 | 66/101 | 73/101 | 7 | 0 | 0 | 8 | 24 | 0 |  
- [ ] 独立/组合数值相同：镜片守卫与数量字段本轮一律**只产候选不自动改**，两口径不产生分歧（差异仅在是否经 dispatcher 统一结构）。
- [ ] 误纠 = 0：基线命中的 66 格无一被改错。
- [ ] 三、9 个核心问题（第三轮边界内）
- [ ] 任务书正文未逐条列出 9 问原文，以下按本轮 Step 2–9 的工作分解与 Round2 七个核心问题的延续作答；若 PD 的 9 问另有所指，请提供原文，我据实改写（不改结论）。
- [ ] **最佳策略 / 是否建议迁移？** 加工要求短码吸附可迁移：独立 17 行验证 7/17→11/17（新增 4、误纠 0）。订单闭集吸附可迁移：3 个真实订单号唯一命中纠对、14 个占位词零触发。镜片守卫降为复核候选（不自动改），数量字段只产候选——这两类**不建议自动迁移**。整体：交 owner 决定，本轮不自动合并。
- [ ] **哪些字段需要独立策略？** 四个：订单编号（闭集）、镜片种类（结构化+守卫）、加工要求（有限词典+膜系族守卫）、数量（小数点保护+多视图候选）。Round2 结论不变，本轮把每类做成了可复用模块并实测。
- [ ] **4 个真错的进展？** 行7 `16.5→163.5`：多视图候选已保留（2/6 票），多数表决仍选错，复核可见。行6 `7005→70.5`：孤立 0/.5 规则产出候选，但六视图毫无小数点像素证据，**只能产候选**。行12（任务书行号；实测行16）`ZW-480→EW-480`：订单闭集唯一命中纠对。行21 `1.60MR-8球模→1.60MR-8球`：守卫二次归一产出候选，复核可见。**自动纠对 2 个（行12 订单 + 无，另 4 个加工短码），候选覆盖 4 个真错中的 2 个（行6/7/21，行12 已自动纠对）**。
- [ ] **是否出现误纠？** 0。101 格基线命中 66 格，策略自动采用 7 处（加工4+订单3）全部命中真值；镜片/数量候选不自动采用，不产生误纠。
- [ ] **新增命中多少？** 7 格（101 格口径）：加工 4（行7/10/13/17）+ 订单 3（行11/12/20）。
- [ ] **复核多少？** 24 格（订单/镜片/数量/加工中候选未自动采用者）；其中 3 格的候选含业务真值，需人工判断；多数为启发式小数点候选噪音（`dot_before_last` 15）。
- [ ] **未解析多少？** 0 格（101 格内策略均有结论或保持原值）。
- [ ] **1128 独立图结果？** 336 格生成 **73 个候选**（`second_image_candidate_review.csv`），全部 `truth_status=待人工标注`；**不评价准确率、不反调规则**，订单闭集仅用 1127 业务真值+1128 自身非占位文本动态扩展。
- [ ] **生产迁移建议？** 建议只迁移「订单闭集唯一命中自动采用」+「加工短码吸附（族守卫）」两条，其余保持候选+复核；由 owner 决定，本轮代码零触碰生产脚本。

## 四、SHA 复查（每步复查，始终一致）

- `加硬表识别/scripts/recognize.py` = `5ff4fdf0c84a3f3ff9dc5d4f98bc769107cfe473e87bf8d42c0d765d8f55049f`
- `加硬表识别/scripts/abbr_map.py` = `8ae65e53bd235ad63ae05e4a3714168de6a2fbfb28fee2db4ae6de2abb04ef83`
- `加硬表识别/scripts/day_rules.py` = `3806ad0ab8b29432350e2afc7253962f81034acf937ea56f80f9e9b2a292b7fa`

> 任务书预期 recognize=`b03f0910…`，开工实测即 `5ff4fdf0…`（git worktree 已 modified，属 T3 他人改动）。开工时 T3 worker（ctx_bd479120a02c）仍在改该文件，PD 已独立复核开工 SHA 亦为 `5ff4fdf0…`；T3 收工后 recognize.py 冻结为最终 `5ff4fdf0c84a3f3ff9dc5d4f98bc769107cfe473e87bf8d42c0d765d8f55049f`，abbr_map=`8ae65e53…` / day_rules=`3806ad0a…` 与任务书一致且全程不变。按红线 3：记录、不回滚、不触碰生产脚本。

## 五、限制与后续

- 行6 数量只能靠候选 + 人工复核；图像无小数点像素证据，任何「自动纠」都会引入误纠风险。
- 镜片 `非/球/模/Plus/UV` 的写法口径分歧（owner 覆盖层 vs golden.json）不是 OCR 错误，本轮按 owner 覆盖层计数。
- 数量启发式候选存在噪音（整数末尾非零即产 `dot_before_last`），如需收敛由 owner 提供逐列合法值闭集后过滤（ponytail 注释已标升级路径）。
