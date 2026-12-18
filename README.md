# 加硬表识别（OCR-HC）

手写表单照片 → 直接可用的成品 Excel。不用复核、不用二次填表，出来就是能交给业务处的版式。

## 这是什么

工厂「加硬 / 镀膜」工序每天手写三张单子，本仓库把它们 OCR 成电子成品表。三条链路：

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

- **工作区整理（2026-12-18）**：根目录旧报告/清单已清理，验证记录归入 `runs/verification/`，skill 交付包生成到 `release/加硬表识别-skill.zip`；整理改动尚未提交 Git。
- **V1.0 重做已完成**，commit `dd17117`，`master` 与 remote 同步。
- **Release v1.1**：https://github.com/Aaron-YuchengZhu/OCR-HC/releases/tag/v1.1
  附件 `jiaying-shibie-v1.1.exe`（149,201,726 B，sha256 `64d5812…b64e2`），与仓库 `release/standalone/加硬表识别.exe` 及本机部署 exe 同一构建。
  仓库为 private，附件仅授权成员可见。
- 四道自检全绿 + 无 DSH 环境硬门槛通过（清空 `DSH*` / `PYTHONPATH` 后 exe `--selftest` Golden 60/60，真实图出 `11月镀膜镜片检验日报表.xlsx`）。

## 已知限制

- **表5 分项不可精确**：手写字迹的字符级噪声（小数点丢失 `3.5`→`35`、相邻格串行 `100`+`9`→`109`、空行读成 `1`）无法靠列定位修掉，分项数值如实标注、不硬凑。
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
  ocr_feedback/        反馈学习实验（代码 / 测试 / 设计文档）
  ocr_optimization/    准确率优化实验（代码 / 报告）
runs/
  production/          识别产出（表2 / 表4 / 表5 / 校验清单 / 报告 / 差异报告）
  verification/        回归与验证测试记录（含 ocr_feedback 各阶段验证报告）
archive/
  legacy_app/OCR-HC.zip 旧版归档包
镜片生产检验报表字段映射规则_V1.0.md   唯一执行标准
_pkgs/                 依赖（gitignored）
```

exe 体积 142 MiB 超 GitHub 单文件 100 MB 上限，不入库，走 Release 附件分发。
