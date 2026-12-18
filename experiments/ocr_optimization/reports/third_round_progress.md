# OCR-HC 第三轮优化实验 — 进度检查点（追加式）

> 本文件按 Step 顺序**追加**检查点，不覆盖。口径：成品行=baseline.csv 口径；真值=业务表 sheet27 + owner 覆盖层；绝不重跑生产 OCR。

## 开工状态（SHA 记录）

- 权威路径 `加硬表识别/scripts/`：recognize.py = `5ff4fdf0c84a3f3ff9dc5d4f98bc769107cfe473e87bf8d42c0d765d8f55049f`；abbr_map.py = `8ae65e53bd235ad63ae05e4a3714168de6a2fbfb28fee2db4ae6de2abb04ef83`；day_rules.py = `3806ad0ab8b29432350e2afc7253962f81034acf937ea56f80f9e9b2a292b7fa`。
- 任务书给定 recognize.py 期望 `b03f0910…`；开工实测为 `5ff4fdf0…`（git 工作区已改 222+/16-，非本 worker 所致）。按任务书硬红线 3：仅记录、说明非本轮改动、**不回滚**；abbr_map.py / day_rules.py 与开工值完全一致。
- 补充（PD 确认 msg_658503b2710a / 交接收工 msg_2d142f47b928）：开工时 T3 worker（ctx_bd479120a02c）仍在改 recognize.py，PD 独立复核开工 SHA 亦为 `5ff4fdf0…`，本轮开工基线正式更新为该值；T3 收工后 recognize.py 冻结为最终 `5ff4fdf0c84a3f3ff9dc5d4f98bc769107cfe473e87bf8d42c0d765d8f55049f`，不再变化。后续每步复查若它再变只记录新值，不停报；abbr_map.py `8ae65e53…` / day_rules.py `3806ad0a…` 与任务书一致且全程不变。
- 交付包副本 `交付包/OCR-HC/scripts/` 另有一套旧 SHA（recognize `5b128447…`、abbr_map `65ad3afe…`），非权威路径，本轮不碰。

---

## Step 2 检查点 — quantity_inference.py

- 产出文件：`src/field_strategies/quantity_inference.py`（含 `infer_quantity` / `_demo`）。
- 自检：venv python 直接跑 `_demo()` → `quantity_inference OK`；断言覆盖：行6 `7005→70.5` 候选产出且 `raw_ocr/base` 未覆盖、`recommended is None`；行7 `163.5` 保留为 2/6 票多视图候选；干净值 `47.5` 不制造候选；1128 list 形态 views 可读。
- 三脚本 SHA 复查：recognize `5ff4fdf0…`（同开工值，未变）、abbr_map `8ae65e53…`、day_rules `3806ad0a…`（后两者与开工值一致）→ 本轮代码零改动生产脚本。
- 结论：数量候选推断器就绪，只产候选不覆盖原值；行6/行7 两真错候选机制验证通过，进入 Step 3 做 1127 单元验证。

---

## Step 3 检查点 — 1127 两个数量真错单元验证

- 产出文件：`src/field_strategies/quantity_validation.py`（含 `validate()` / `_demo()`，只读 baseline_records.json + 业务表，不重跑 OCR）。
- 自检结果：venv python 跑 `_demo()` → `quantity_validation OK`；逐条断言：
  - 行6：`base=7005.0`、`raw_ocr='7005'` 未变；业务真值 `70.5` 作为候选产出（`truth_candidate_present=True`）；`needs_review=True`。六视图 `7005×4 + 7OD5×2` 无小数点证据 → 只产候选 + 标复核，不改原值。
  - 行7：`base=16.5`、`raw_ocr='16.5'` 未变；视图票 `16.5→4票`、`163.5→2票`，多数票 16.5 是错的，正确值 `163.5` 作为多视图候选保留（`truth_candidate_present=True`）；`needs_review=True`。
  - 两行 `base_unchanged=True`（生产值与原文逐字保留）。
- 三脚本 SHA 复查：recognize `5ff4fdf0…`（未变）、abbr_map `8ae65e53…`、day_rules `3806ad0a…`（均与开工值一致）→ 本轮零改动生产脚本。
- 结论：两个真错按「只产候选 + 标复核、不覆盖原值」口径验证通过，进入 Step 4 实现订单/镜片策略。

---

## Step 4 检查点 — order_match.py + lens_parser.py

- 产出文件：`src/field_strategies/order_match.py`、`src/field_strategies/lens_parser.py`（各含 `_demo()`）。
- order_match 自检：`order_match OK` — 行11 `J0P2611039→JOP2611039`、行12 `ZW-480→EW-480`、行20 `OPT-595→OPT-599` 三真错均唯一闭集命中自动采用；行13 `CI-148` 保持；14 格占位词（订单号/订单要/返工/VZ订单号等）全部 `no_change`（误纠=0 前提）；`nearest_placeholder` 显式抑制；多近邻构造值进 `manual_review`；动态闭集加载（业务表 B 列 + `extra_orders` 接 1128 新订单）验证通过。
- lens_parser 自检：`lens_parser OK` — 行21 `1.60` 一次归一误补「模」，守卫生效产出候选 `1.60MR-8球`；行11 `1.60级8模P`（含材料字+Plus）守卫不触发（防误纠）；行16 `1.60v-8c60` 派生直径 `￠60`、`lens_type_no_diameter=1.60MR-8球`、`raw_text` 原样；行19 末尾无直径不拆；空值不崩；`ROW_CALIBER_CONFLICT` 记录行12/行16 差4冲突。
- 三脚本 SHA 复查：recognize `5ff4fdf0…`（未变）、abbr_map `8ae65e53…`、day_rules `3806ad0a…`（均与开工值一致）→ 本轮零改动生产脚本（lens_parser 只调用纯字符串 `abbr_map.norm_lens`，不改它）。
- 结论：订单闭集（唯一候选自动采用、多候选复核、占位抑制、动态加载）与镜片结构化（守卫二次归一 + 直径派生视图 + 行号冲突记录）就绪，进入 Step 5 加工要求策略。

---

## Step 5 检查点 — process_match.py

- 产出文件：`src/field_strategies/process_match.py`（含 `match_process` / `evaluate_process` / `_demo()`）。
- 自检：`process_match OK` — 有限词典 + 短串吸附；17 行命中率 **基线 7/17 → 策略 11/17**（新增 4、误纠 0、误纠率 0），`recommend_migrate=True`（误纠=0 才建议迁移）。
  - 4 个安全新增：行7/10 `PEM→PEMI`、行13 `PSH→PSHHT`、行17 `SH→SHHT`（整格干净短码，业务闭集唯一）。
  - 防雾膜≠防滑膜：`family_of` 区分 PEMI=防雾膜族 / PSHHT·SHHT=防滑膜族；`防滑PEM` 触发族冲突守卫→`manual_review` 不自动改；带修饰词（蓝膜PSH/蓝SH/防雾PEM）只产候选进复核；已规范长串（PSH-HT/SH-HT/HCT/特殊EMI/防雾膜PSH-HT）保持原值不重写连字符。
- 三脚本 SHA 复查：recognize `5ff4fdf0…`（未变）、abbr_map `8ae65e53…`、day_rules `3806ad0a…`（均与开工值一致）→ 本轮零改动生产脚本。
- 结论：加工要求短串吸附在 17 行口径下误纠=0、建议迁移；带修饰词的膜系格保守进复核，进入 Step 6 统一 dispatcher。

---

## Step 6 检查点 — dispatcher.py

- 产出文件：`src/field_strategies/dispatcher.py`（含 `dispatch_cell` / `_demo()`）。
- 自检：`dispatcher OK` — 统一状态枚举 `exact_match / corrected_candidate / manual_review / unresolved / no_change`；串起 order_match / lens_parser / process_match / quantity_inference；结构化输出 `{field, raw_ocr, original, candidates, recommended, status, rationale, strategy}`；不修改输入。
  - 断言覆盖：行11 订单 `J0P2611039→JOP2611039` corrected_candidate、行13 `CI-148` exact_match、占位词 no_change；行21 镜片守卫候选 manual_review、行11 镜片 exact_match；行7 `PEM→PEMI` corrected_candidate、行6 膜系 no_change；行6 数量只产候选 + manual_review 且 recommended 恒 None；备注 no_change。
  - 数量字段本轮一律不自动采用（推荐值恒 None）。
- 三脚本 SHA 复查：recognize `5ff4fdf0…`（未变）、abbr_map `8ae65e53…`、day_rules `3806ad0a…`（均与开工值一致）→ 本轮零改动生产脚本。
- 结论：统一分派器就绪，进入 Step 7 做 1127 全量 101 格回归（独立 + 组合两口径）。

---

## Step 7 检查点 — 1127 全量 101 格回归

- 产出文件：`src/run_third_round.py`、`src/evaluate_third_round.py`；产物 `data/artifacts/third_round/results_1127.json`（101 格 ×独立/组合两模式）、`data/artifacts/third_round/evaluation_1127.json`。
- 自检：`run_third_round OK` + `evaluate_third_round OK`；真值=业务表 sheet27 + owner 覆盖层；只读 baseline_records.json，未重跑 OCR。
  - **101 格（有业务真值格）**：基线命中 **66/101**；独立口径 **66→73**（新增 **7**、误纠 **0**、误纠率 0）；组合口径同为 **66→73**（新增 7、误纠 0）。推荐自动采用 **8 格**；复核 **24 格**（策略显式 manual_review，或有候选但未自动采用：镜片/数量只产候选）；未解析 0。
  - 7 个新增全为唯一候选安全采用：行7/10 加工 `PEM→PEMI`、行13 `PSH→PSHHT`、行17 `SH→SHHT`、行11 订单 `J0P→JOP2611039`、行12 `ZW-480→EW-480`、行20 `OPT-595→OPT-599`。误纠=0（原对格无一被改错）。
  - 坑已修：evaluate 初版把 `business_hit` 的 field 写死成 `"f"`，对文本字段退化为数值比较 → 命中被低估成 48；改为 `cell["field"]` 后得正确 66→73。
  - 独立/组合两口径数值相同：本轮镜片/数量一律只产候选不自动采用，故两口径不产生分歧（差异仅在是否复用 dispatcher 的结构，结果一致）。
- 三脚本 SHA 复查：recognize `5ff4fdf0…`（未变）、abbr_map `8ae65e53…`、day_rules `3806ad0a…`（均与开工值一致）→ 本轮零改动生产脚本。
- 结论：101 格回归新增 7、误纠 0，进入 Step 8 处理 1128 独立图（只产候选、不评价准确率、不反调规则）。

---

## Step 8 检查点 — 1128 独立图候选

- 产出文件：`src/run_second_image.py`；产物 `reports/second_image_candidate_review.csv`（336 格全覆盖）。
- 自检：`run_second_image OK` —— 只读 `reports/second_image_raw.json`，未读 golden、未算命中、未反调任何策略规则、未回写 1127 产物。
  - **候选 73 格**（has_candidate=1）：manual_review 66 + exact_match 25 + unresolved 13 + no_change 232 + corrected_candidate 0。
  - 订单闭集 = 1127 业务真值订单 + 1128 图自身非占位订单文本动态扩展；无外部真值注入。
  - 每行 `truth_status` 恒为「待人工标注」；`rationale` 给候选理由；不评价准确率（无可靠真值）。
- 三脚本 SHA 复查：recognize `5ff4fdf0…`（未变）、abbr_map `8ae65e53…`、day_rules `3806ad0a…`（均与开工值一致）→ 本轮零改动生产脚本。
- 结论：1128 共 73 个候选待人工复核，进入 Step 9 汇总 __init__/notebook/六报告 + 9 问题答案。

---

## Step 9 检查点 — 汇总交付

- 产出文件：
  - `src/field_strategies/__init__.py`（六模块统一导出）。
  - `notebooks/third_round_analysis.ipynb`（12 cells，真实 kernel 跑通 `errors=0`；用现有 `notebooks/run_notebooks.py` 执行，依赖沙箱可写的 `.jupyter/` 运行时目录）。
  - `src/build_third_reports.py` + 六报告：`reports/third_round_summary.md`、`third_round_comparison.csv`(101 行)、`quantity_candidate_analysis.csv`(19 行)、`field_strategy_results.csv`(101 行)、`false_correction_analysis.csv`(无误纠)、`second_image_candidate_review.csv`(336 行，Step 8 生成)。
- 自检：`nbclient` 真实 kernel 执行 notebook → `cells=12 errors=0`；四个 CSV 行数正确的断言通过；`__init__.py` 导入六模块无异常。
  - 坑已修：notebook 首次 FAIL 因 `order_match.py` 独立运行时 `from evaluation import edit_distance` 找不到 src/ → 给 order_match 加与其余策略一致的 kernel_setup bootstrap 前导；subprocess 子进程加 `PYTHONIOENCODING=utf-8` 避免 GBK 控制台 UnicodeEncodeError；修复后全绿。
  - 9 个核心问题：任务书正文未逐条列原文，按 Step 2–9 工作分解 + Round2 七问延续在 `third_round_summary.md` 作答，并显式注明「若 PD 的 9 问另有所指请给原文，据实改写不改结论」。
- 三脚本 SHA 复查：recognize `5ff4fdf0…`（未变）、abbr_map `8ae65e53…`、day_rules `3806ad0a…`（均与开工值一致）→ 本轮零改动生产脚本。
- 结论：Step 2–9 全部完成；进入交付前总自检（全模块 demo、notebook、SHA、git status、未 push），随后发 worker_done。

---

## 交付前总自检（最终）

- 六个策略模块 `_demo()`/`assert` 全通过（venv）：quantity_inference / quantity_validation / order_match / lens_parser / process_match / dispatcher。
- 三个执行脚本全通过：`run_third_round`（101×2）、`evaluate_third_round`（66→73，新增7、误纠0）、`run_second_image`（336→73候选）。
- `third_round_analysis.ipynb`：12 cells，真实 kernel `errors=0`。
- 三脚本 SHA 终检：recognize `5ff4fdf0…`（开工即此值，T3 他人改动，非本轮，未回滚）、abbr_map `8ae65e53…`、day_rules `3806ad0a…`（均与开工值一致）→ 本轮零改动生产脚本。
- 越界核查：`git status` 里 `output/`、`加硬表识别/`、`交付包/` 的改动均为开工前既存（他人/T3），本 worker 全部写入经 `git status --porcelain experiments/` 确认仅在 `experiments/` 内；golden 三 Excel、`加硬表识别/data/golden.json`、`src/owner_truth.py`、前两轮报告 mtime 均早于本轮写入时间、零改动；未 push（分支 `master...origin/master` 无本轮提交）。
