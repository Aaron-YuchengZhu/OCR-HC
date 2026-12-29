---
name: 加硬表识别
description: 把手工填写的「加硬生产记录表」或「加硬/镀膜镜片检验日报表」照片识别并输出为直接可用的成品 Excel（1:1 复刻版式）。当用户提供手写生产表单照片并要求识别、填表、转成 Excel 时触发。
---

# 加硬表识别

用户给手写表单照片，本 skill 输出填好的成品 Excel——**拿到就能用**，不是复核表、待确认清单或中间产物。

## 两条业务链路（正式名称）

1. **加硬生产记录表链路**：手写加硬生产记录表 → OCR 转录成同版式电子「加硬生产记录表」→ 再转录成新格式「加镀日报表」。
2. **镜片检验日报表链路**：手写「加硬/镀膜镜片检验日报表」→ OCR 转录成不同格式电子「镀膜镜片检验日报表」。

旧素材名映射（已全量改正）：检验日报表 → 加硬/镀膜镜片检验日报表（手写）；检验报表汇总 / 检验日报表汇总版 → 镀膜镜片检验日报表（电子成品）。

业务处成品（唯一对照 golden）在 `data/reference/golden/`：`11月加硬生产记录表.xlsx`、`11月加镀日报表.xls`、`11月镀膜报表.xlsx`（后者内容标题即「镀膜镜片检验日报表」）。

## 何时触发

- 用户给出手写「加硬生产记录表」照片并要求识别、填表、转 Excel
- 用户给出手写「加硬/镀膜镜片检验日报表」（单机单班）照片并要求识别、转 Excel
- 用户要求把多张「加硬/镀膜镜片检验日报表」小票聚合成单页整天的电子「镀膜镜片检验日报表」（表5）

## 输入

一个目录，按三类分放照片：

```
照片目录/
  加硬生产记录表/*.jpg
  加硬镀膜镜片检验日报表/*.jpg   （手写输入，旧名 检验日报表）
  镀膜镜片检验日报表/*.jpg       （可选，仅目标版式参考）
```

## 输出

```
输出目录/
  加硬生产记录表/<原文件名>.xlsx           每张照片一张成品表
  加硬镀膜镜片检验日报表/                   （不再输出逐行明细；33张小票为输入）
  镀膜镜片检验日报表/11月镀膜镜片检验日报表.xlsx   表5：单文件月表，每日期一个 sheet，按 日期→镀膜班组→机号(炉号拆分)→直径 聚合，结构对齐 data/reference/golden/11月镀膜报表.xlsx
  加镀检验日报表/加镀日NNNN.xlsx          表4：单页整天，按加硬班组×镜片种类二分类聚合，结构对齐 data/reference/golden/11月加镀日报表.xls
  校验清单.xlsx                            算术对不上的明细（不污染成品表）
  报告.md                                  处理张数/行数/校验统计

V1.0：表5「镀膜镜片检验日报表」输出为单文件月表（每日期一个 sheet），表4「加镀检验日报表」为单页整天；两者表5班组=表3顶部镀膜班组，表4班组=完成检验工号末位字母(加硬班组)，禁止混淆。
```

## 用法

```bash
# 依赖外置：rapidocr / onnxruntime / opencv-python / numpy / openpyxl
# 默认从 repo 自带 _pkgs 加载，可用 DSH_OCR_PKGS 覆盖
python scripts/recognize.py <照片目录> <输出目录>

# 金标准自检（60 项，全过才算达标）
python scripts/recognize.py --selftest
```

## 识别后复核（可选，Feedback Engine）

识别完成后，可选用 `experiments/ocr_feedback` 的复核队列，对低置信度、多视图不一致、规则冲突或算术异常的格子逐项确认。复核只写 Engine 自己的 SQLite，不改生产脚本、词典、Golden、EXE 或已生成的成品 Excel；不复核也能得到成品表。

Engine 只用 Python 标准库，但内部调用 `scripts/recognize.py`，需要能加载 `_pkgs`（numpy/onnxruntime 等）的 Python 3.12 环境。

```bash
# 在仓库根下执行
cd experiments/ocr_feedback

# 1) 识别并生成证据、自动入队（输出成品表；--no-ingest 只生成证据不入队）
python -B -m feedback_engine.cli --root ../.. feedback recognize \
  --src ../../data/source/手写生产表 --out ../../runs/<输出目录>

# 2) 取待复核项（默认 pending；--limit 控制条数，--field 按字段过滤）
python -B -m feedback_engine.cli --root ../.. review list --batch <batch_id> --status pending --limit 1

# 3) 逐条决策
python -B -m feedback_engine.cli --root ../.. review confirm       --id <record_id> --reviewer <name>
python -B -m feedback_engine.cli --root ../.. review submit        --id <record_id> --value "<新值>" --source manual --reviewer <name>
python -B -m feedback_engine.cli --root ../.. review submit        --id <record_id> --value "<候选值>" --source candidate --candidate-ref <候选引用> --reviewer <name>
python -B -m feedback_engine.cli --root ../.. review keep-original --id <record_id> --reviewer <name>
python -B -m feedback_engine.cli --root ../.. review skip          --id <record_id>
python -B -m feedback_engine.cli --root ../.. review reject        --id <record_id> --reason "<原因>" --reviewer <name>

# 4) 查看批次统计
python -B -m feedback_engine.cli --root ../.. review summary --batch <batch_id>

# 4.5) 可选：给带 OCR_LOW_CONFIDENCE / OCR_VOTE_DISAGREE / NUM_UNPARSEABLE 标记的 pending 记录生成 GLM VLM 候选
#      只追加 suggested_candidates（source=vlm:<model>），不改 final_value / review_status；失败记 no-opinion 不阻塞
#      Key 从环境变量 ZP_KEY 或仓库根 .env 读取；--dry-run 只列目标不调用 API
python -B -m feedback_engine.cli --root ../.. vlm run --batch <batch_id> [--limit N] [--record-id <id>] [--dry-run]
#      VLM 意见必须人工确认，与步骤 3 相同：
python -B -m feedback_engine.cli --root ../.. review submit --id <record_id> --value "<VLM候选值>" \
  --source candidate --candidate-ref vlm:glm-4.1v-thinking-flash --reviewer <name>

# 5) 从已提交修正中提取知识候选（pending，不会自动进入生产）
python -B -m feedback_engine.cli --root ../.. knowledge derive --batch <batch_id>
```

复核交互规则：

- 展示每条时给出：记录 id、字段、行列、`raw_ocr`、`final_value`、`original_value`、`rule_value`、置信度、视图票型、标记（flags）、候选值、图片路径（`image.path` 或裁图 `crop_path`）。`review list` 的 `image`/`suggested_candidates` 字段可直接用。
- 每提交一条立刻落库；中途退出后用 `review list --status pending` 继续。`review skip` 不改变状态（仍为 pending），需要自己记住本次已跳过的 id，避免重复展示。`review cancel` 需 `--reason`。
- 图片缺失或哈希变化时 `review get` 报 `IMAGE_NOT_FOUND` / `IMAGE_CHANGED`（退出码 5），不静默继续；需要原样保留时用 `--allow-changed-image` 读取并保留 warning。
- 只能单轮交互时，用 `review list` 一次列出若干项，收集用户回复后写入 `decisions.json`，数组元素为 `{"record_id": "...", "action": "confirm|submit|keep_original|skip|reject", "value": "...", "reason": "...", "candidate_ref": "...", "reviewer": "...", "supersede": false}`，再调用 `review submit-batch --file <项目内相对路径>`（加 `--atomic` 为全部成功或全部回滚）。
- 真实 WorkBuddy 多轮交互尚未实测；在实测通过前，按人工 CLI 流程或单轮批量兜底使用。

**注意与区分：** `review` 记录是复核证据，不是生产词典。`knowledge derive` 产出的候选需人工审批，未批准前不影响识别结果。

## 识别标准

**新规则（2026-12-10，优先）：种类名称识别要求大幅下降，见 `识别规则.md`（本目录）。**
只保留 1.499/1.50 与 MR7/8 二分类 + 直径（识别到才写 `￠65/￠70/￠75`，默认留空）；
材料分类不设独立列，并入「镜片种类」单元格显示（如 `1.499/1.50 球`、`MR7/8 非`）；
检验工号拆出「加硬班组」字母单列，前面的检验工代号不单独成列；
检验数量里的「两点/三点水」样符号 = 0.5；按 班组→机号(数值升序)→工号 排序；
占比%写 Excel 公式、不在 Python 算死；按加硬班组聚合到「加镀检验日报表」（单页整天）。
下面 2026-12-09 三条铁律仅用于旧加硬表 golden 回归自检，
不再作为检验日报表种类的全量精确转录要求。自检入口：`scripts/day_rules.py`、`scripts/selftest_newrules.py`。

### 旧标准（2026-12-09，仅加硬生产记录表 golden 回归）

三条铁律：
1. 折射率原样保留（用户手写 1.6/1.60 混用，不强行统一）。
2. 膜系/材料/UV：有闭集依据才替换，推断不出原样保留 + 黄色批注。
3. 产品/客户代号（PLUS/M2/RW/WP/MEI/HK/CF）无法确定，绝不猜。

- 镜片种类 = 折射率 + 面型 + UV/材料；面型：非/非球/双非/珠=非球面，球/球模=球面；闭集见 `data/加工名称缩写.csv`。
- 加工要求 = 膜系闭集（SH-HT/PSH-HT/EMI/PEMI/HCT/PHC/PSH/防雾膜/蓝膜等）；手写 m 驼峰常被读成 22/21，按 `data/golden.json` 金标准映射还原。
- 订单编号：字母前缀+数字原样保留；占位词（订单要/单灭/返2）归一为「订单号/返工」，带前缀保留（VZ单灭→VZ订单号）。
- 表头：班组大写字母、班次白/夜、记录人 2~4 个中文字；1127夜班的 E 班/邵洪强已写死修正。

### 客户与品名素材库（data/catalog/素材库_精简.json）

潦草手写还原不了时，按以下顺序查素材库：

1. `订单前缀映射`：17 组前缀→客户（EW=阿联酋Eyewa、CI=西班牙Cione、OPT=澳洲OPTICARE、
   KITS=加拿大KITS、MEI=香港MEI Next、LA/IOS=阿根廷INTERNACIONAL、WP=Warby Parker、
   STAR=加拿大Star Vision、OC=阿曼Optic Center、JOP=浙江东方光学、HK=珠海茂信…）。
   16/17 已连到 U8 客户编码；JOP 在 U8 表缺席，单独标注。
2. `客户主表`：661 组 U8 客户编码（GW/GN+6位）↔ 客户名称。
3. `加工缩写`：53 个闭集缩写，与 `加工名称缩写.csv` 同源。

**注意**：手写订单前缀与 U8 编码通过客户名称桥接，不是直接一套编号。
VZ/ZW/J0P 等车间简写在发货计划里查无此前缀——J0P 实为 JOP（字母 O），
VZ/ZW 无对应，一律按占位词或原样保留，不要强行映射到客户。

精简素材库与全量素材库均外置在仓库 `data/catalog/`（不在 skill 目录内）：
`data/catalog/素材库_精简.json`（潦草前缀还原时查）、
`data/catalog/素材库全量.json`（22663 条客户品名↔公司存货名映射 + HKO/LA 品名对照，用于英文订单核对）。
两者手写表单自动识别都不加载，只在人工还原时按需查阅。

## 算术校验

- 加硬表：新片投产 + 返工投产 = 加硬合格 + 垃圾点 + 加硬报废 + 返工退膜
- 表5 镀膜镜片检验日报表：检验数量 = A+B+C+返工+报废（校验口径，输出用 Excel 公式 =SUM(G:K)）；实际写入值取表3「检验数量」源字段（分项列逐票漂移、反算不可靠，见差异报告）+ CAP1500 清洗；投产=F+Q+T；各缺陷占比% = 缺陷/检验数量*100（Excel 公式）；品种质量/个人质量沿用 Golden 公式；检验数量=0 时占比列 #DIV/0! 为正常输出

对不上的行**不编数字凑平**，良品率留空，进 `校验清单.xlsx`。成品表保持干净。

OCR 连读垃圾值清洗分两级：`parse_number` 单格上限 20000（表2/表4 日报口径）；表5 小票分项上限 `T5_CLEAN_CAP=1500`（实测 Golden 全天 A 才 14357、单票几百量级，20000 会把连读串放进来致 8.3x 偏高）。表5 分项数值受小票手写字迹质量限制（小数点丢失/相邻格串行/空行噪声），不可精确，如实标注不硬凑；列漂移已定位、动态列定位算法已验证有效，详见 `runs/production/差异报告.md`。算术不闭合两向大差属逐行 OCR 误读、非公式口径，一阶段不强行闭合。

## 金标准

验收基准（业主 2026-12-11 拍板，推翻 12-10 口径）：以 golden 三份成品表为唯一金标准，验收=聚合后合计数值与 Golden 对齐（不要求小票逐行一一映射）。`data/golden.json` 降为参考（仍保留、零改），其 60 项自检用于逻辑回归验证，不再作为验收基准。

## 文件用途

| 文件 | 用途 |
| --- | --- |
| `scripts/recognize.py` | 唯一入口：输入照片目录 → 识别 + 生成成品 Excel + 校验清单 + 报告 |
| `scripts/abbr_map.py` | 领域缩写规范化（闭集 + 金标准映射） |
| `data/加工名称缩写.csv` | 53 个缩写闭集，规范化依据 |
| `data/golden.json` | 金标准 60 项 + 自检用 OCR 输入 |
| `data/catalog/素材库_精简.json`（仓库根下，外置） | 17 组订单前缀→客户→U8编码、661 组客户主表、加工缩写；潦草手写还原时查。因代码不加载、仅供人读，按 ≤5 文件约束外置 |
