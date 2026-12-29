# 加硬表识别（OCR-HC）

本仓库包含两条相关工作流：生产识别工具可将手写表单照片生成成品 Excel；当前迭代重点是 OCR-HC 反馈复核系统，通过人工核对和映射词典持续改进识别结果。

## 这是什么

工厂「加硬 / 镀膜」工序每天手写生产记录和检验日报。本仓库当前包含生产识别工具，以及用于识别结果入库、人工复核和词典学习的反馈系统。生产工具支持以下成品表链路：

| 链路 | 输入（手写） | 输出（电子成品） |
| --- | --- | --- |
| 一 | 表1【加硬生产记录表】 | 表2 电子加硬生产记录表（1:1 复刻版式）+ 表4 加镀检验日报表 |
| 二 | 表3【加硬/镀膜镜片检验日报表】小票 | 表4 加镀检验日报表（加硬业务，单页整天） |
| 三 | 表3 小票 + 当日汇总图 | 表5 镀膜镜片检验日报表（镀膜业务，单文件月表、每日期一 sheet） |

口径以 **[`镜片生产检验报表字段映射规则_V1.0.md`](镜片生产检验报表字段映射规则_V1.0.md)** 为唯一执行标准，本文与任何文档冲突时以它为准。

## 两种用法

### A. WorkBuddy skill（机器人自动跑）

把 `production/加硬表识别/` 整个装到 WorkBuddy 的 skill 目录（安装后的目录名保持 `加硬表识别/`），机器人读 `SKILL.md` 的指令干活：

交付用的 skill 压缩包在 `release/加硬表识别-skill.zip`（顶层目录 `加硬表识别/`，由 `production/加硬表识别/` 打包）。

```
<WorkBuddy skill 根>/加硬表识别/
  SKILL.md            机器人指令（含运行方式）
  识别规则.md          口径摘要与实现落地说明
  scripts/            源码，供读规则与排查
  data/               金标准 golden.json、加工名称缩写.csv、领域映射表.csv
```

识别**一律调本机固定目录的 exe**，不直接跑 `scripts/` 里的脚本（那些依赖仓库 `_pkgs`，别的机器未必有）：

```bash
"<本机固定目录>/加硬表识别.exe" <照片目录> <输出目录>
"<本机固定目录>/加硬表识别.exe" --selftest     # 输出 Golden 60/60 通过即内置资源完整
```

本机当前部署实例：skill 在 `E:\Users\Administrator\Documents\skills\加硬表识别\`（`C:\Users\Administrator\.workbuddy\skills` 是指向它的 junction，因为 WorkBuddy 写死该根目录），exe 在 `E:\Users\Administrator\Documents\产出工具\加硬表识别.exe`。**路径按各机部署而定**，`SKILL.md` 里写的是本机实例。

### B. 独立工具（不装 skill、不装 Python）

`release/standalone/` 里一个 exe + 一个 bat：

```
加硬表识别.exe    识别核心（内置 Python 运行库、OCR 模型、金标准数据）
一键识别.bat      把照片目录拖到图标上就跑
使用说明.md
```

1. 照片按三类子目录放好（见下）。
2. 把照片目录拖到 `一键识别.bat` 上，或双击 bat 按提示输入目录。
3. 成品写到 `照片目录\识别结果\`。

首次运行 exe 会解压内置运行库，十几秒属正常。若报 `Could not create temporary directory`，把 `TMP` / `TEMP` 指向可写目录再跑（bat 已自动处理）。

## 输入目录约定

```
照片目录/
  加硬生产记录表/*.jpg           表1 手写生产记录表
  加硬镀膜镜片检验日报表/*.jpg     表3 手写小票（每机每班一张）
  镀膜镜片检验日报表/*.jpg         当日汇总图（表5 需要，缺则表5 为空）
```

## 输出物

```
识别结果/  （或仓库 runs/production/）
  加硬生产记录表/<原名>.xlsx           表2，每张照片一个
  加镀检验日报表/加镀日<日期>.xlsx      表4，单页整天
  镀膜镜片检验日报表/11月镀膜镜片检验日报表.xlsx   表5，单文件月表、每日期一 sheet
  校验清单.xlsx                        算术对不上的行（不进成品表）
  报告.md                             处理张数/行数/校验统计
```

`差异报告.md` 不在 CLI 每次输出中；`runs/production/差异报告.md` 是仓库内的历史分析产物。

成品表保持干净：对不上的行良品率留空并进校验清单，不编数字凑平。识别不确定的格子带黄色批注「OCR 不确定，请核对原图」。

## VLM 复核候选（可选，GLM）

低置信度/多视图冲突的格子可以由 GLM 视觉模型给出「二次识别候选」，**只写入复核队列的 `suggested_candidates`，绝不自动改 `final_value` 或成品表**；必须人工 `review submit --source candidate --candidate-ref vlm:<model>` 确认后才生效。VLM 调用失败只记 no-opinion，不阻塞流程。

- Key 只从环境变量 `ZP_KEY` 或仓库根 `.env` 读取（`.env` 已 gitignore，勿提交）。
- Phase 1 全表验证（1127夜班 golden 60 项，对照 RapidOCR 纯读数）：
  ```bash
  DSH_OCR_PKGS="F:/WorkSpace/镀膜加硬/OCR-HC/runs/empty_pkgs" \
  python -B experiments/ocr_feedback/vlm_eval.py    # 产出 runs/vlm_eval/对比报告.md + 明细 CSV + 原始响应缓存
  ```
  报告结论：VLM 数字格 5/5、算术闭合 16/17 行（RapidOCR 原始读数 12/17 行），适合做低置信数字格候选；文本列 VLM 16/51 明显弱于 RapidOCR+规范化 49/51，只宜作辅助候选；表头 1127夜班 VLM 2/4 vs OCR 4/4（草书人名/字母是难点）。
- Phase 2 复核队列接入（在 `experiments/ocr_feedback` 下执行）：
  ```bash
  python -B -m feedback_engine.cli --root ../.. vlm run --batch <batch_id> [--limit N] [--record-id <id>] [--dry-run]
  python -B -m feedback_engine.cli --root ../.. review submit --id <record_id> --value "<候选值>" \
    --source candidate --candidate-ref vlm:glm-4.1v-thinking-flash --reviewer <name>
  ```
  只处理带 `OCR_LOW_CONFIDENCE` / `OCR_VOTE_DISAGREE` / `NUM_UNPARSEABLE` 标记的 pending 记录；每格按表格线裁图单格送 VLM，数字格返回无法解析为数字时记 no-opinion。

## 执行标准与验收

- 唯一口径：[`镜片生产检验报表字段映射规则_V1.0.md`](镜片生产检验报表字段映射规则_V1.0.md)（154 行，勿改）。
- 金标准：`data/reference/golden/` 下三份业务处成品表（`11月加硬生产记录表.xlsx`、`11月加镀日报表.xls`、`11月镀膜报表.xlsx`）。**三表与 `production/加硬表识别/data/golden.json` 零改动是红线**，验收只比合计不逐行映射。
- 四道自检：
  ```bash
  python production/加硬表识别/scripts/day_rules.py        # 规则单测 27 项
  python production/加硬表识别/scripts/selftest_newrules.py # 端到端自检
  python production/加硬表识别/scripts/recognize.py --selftest  # Golden 60/60
  # 第 4 道：产出回读（列结构、公式、垃圾值上限）
  ```

## 当前状态

- **当前开发主线**：`experiments/ocr_feedback/` 下的反馈引擎与本地 WebUI。主链路为 OCR 证据入库 → VLM 建议（不直接改识别值）→ 人工复核 → 裁图语料与映射词典沉淀。WebUI 仅绑定 `127.0.0.1`。
- **系统交接说明**：当前功能和数据模型以 [`交接文档_系统总览与WebUI.md`](交接文档_系统总览与WebUI.md) 为准；旧阶段交接文档已清理。

- **VLM 复核接入（2026-12-22）**：Phase 1 报告 `runs/vlm_eval/对比报告.md`（VLM 23/60 vs RapidOCR 纯读数 53/60；数字格 VLM 5/5、算术闭合 16/17 vs 12/17）；Phase 2 `feedback_engine` 新增 `vlm run --batch <id>`（纯标准库，候选只写 `suggested_candidates`，人工确认后生效）。改动未提交 Git。
- **人工核对 WebUI（2026-12-27 重做）**：`experiments/ocr_feedback/feedback_engine/webui/`（纯标准库 `http.server`，只绑 `127.0.0.1`）。启动：`cd experiments/ocr_feedback && python -B -m feedback_engine.webui --root .. --port 8765`。界面按「OCR → 校验 → 重命名归档」两步工作流重排：主视图只留 **批次**（卡片列表）和 **校对工作台**（左：队列+按列筛选；右：裁图+候选+校验）；本体归一、识别规则、自动交付、映射词典收进顶栏「设置」下拉（`navMenu`）。确认/提交修正/保留原值/暂存均走 `review.decide`，每次确认实时同步 `runs/labeled/<复核值>/<record_id>.jpg`、核对表 CSV、`runs/training/<字段>/字形字典.csv` 与 `rec_gt.txt`。规则校验：加工要求只允许英文字母/连字符/颜色膜色词，数量列只允许整数或 x.5 或 `-`，含数字的加工要求直接拦下并给候选（均与后端 `recognition_rules.validate_column_value` 一致）。改动未提交 Git。
- **工作区整理（2026-12-18）**：根目录旧报告/清单已清理，验证记录归入 `runs/verification/`，skill 交付包生成到 `release/加硬表识别-skill.zip`；整理改动尚未提交 Git。
- **V1.0 重做已完成**，commit `dd17117`，`master` 与 remote 同步。
- **Release v1.1**：https://github.com/Aaron-YuchengZhu/OCR-HC/releases/tag/v1.1
  附件 `jiaying-shibie-v1.1.exe`（149,201,726 B，sha256 `64d5812…b64e2`），与仓库 `release/standalone/加硬表识别.exe` 及本机部署 exe 同一构建。
  仓库为 private，附件仅授权成员可见。
- 四道自检全绿 + 无 DSH 环境硬门槛通过（清空 `DSH*` / `PYTHONPATH` 后 exe `--selftest` Golden 60/60，真实图出 `11月镀膜镜片检验日报表.xlsx`）。

## 已知限制

- **表5 分项不可精确**：手写字迹的字符级噪声（小数点丢失 `3.5`→`35`、相邻格串行 `100`+`9`→`109`、空行读成 `1`）无法靠列定位修掉，分项数值如实标注、不硬凑。
- **规则盲区（待业主决定是否补规则）**：加硬表算术校验只覆盖 `新片投产 + 返工投产 = 加硬合格 + 垃圾点 + 加硬报废 + 返工退膜`，`旋涂` / `打底` 不在校验范围；实测 1129白班 行19 旋涂 `983` 被 OCR 误读为 `98` 未被任何规则拦截。
- **检验数量直取源字段 + 上限清洗**（`T5_CLEAN_CAP=1500`），不回退分项反算——分项列逐票漂移、反算反而更偏。清洗后与 Golden 差 +1.4%。
- 占比 / 投产 / 合格率 / 合计全部走 Excel 公式（`=SUM(G:K)`、`=F+Q+T`、`=L/F*100`），不在 OCR 环节硬算；检验数量为 0 时 `#DIV/0!` 是正常输出。
- 完整证据链见 [`runs/production/差异报告.md`](runs/production/差异报告.md)。

## 目录结构

```
production/
  加硬表识别/          源码 + 规则（SKILL.md / 识别规则.md / scripts/ / data/）
release/
  加硬表识别-skill.zip  交付用 skill 包（解压后顶层目录为 加硬表识别/）
  standalone/          exe + bat + 使用说明（给不装 skill 的人）
data/
  source/              手写原图（手写生产表/）
  reference/golden/    业务处金标准三表（只读，零改动红线）
  boundary/            12月发货计划和生产计划（边界字典参考，非真值）
  catalog/             加工名称缩写.csv、素材库_精简.json、素材库全量.json（候选数据，未经人工校验）
experiments/
  ocr_feedback/        反馈学习实验（代码 / 测试；vlm_eval.py = Phase 1 评估，feedback_engine = 复核引擎 + VLM 候选）
runs/
  production/          识别产出（表2 / 表4 / 表5 / 校验清单 / 报告 / 差异报告）
  verification/        回归与验证测试记录（含 ocr_feedback 各阶段验证报告）
  vlm_eval/            Phase 1 对比报告 + 逐项/差异明细 CSV + 原始响应缓存
镜片生产检验报表字段映射规则_V1.0.md   唯一执行标准
.env                   ZP_KEY 等本地密钥（已 gitignore，勿提交）
_pkgs/                 依赖（gitignored）
```

exe 体积 142 MiB 超 GitHub 单文件 100 MB 上限，不入库，走 Release 附件分发。
