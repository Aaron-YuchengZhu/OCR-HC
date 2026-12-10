# Task: 验证「加硬表识别」精简 skill 交付是否达标（只读验证 + 报告）

你是验证者。项目根目录：`F:/WorkSpace/镀膜加硬/`。精简 skill 在 `F:/WorkSpace/镀膜加硬/加硬表识别/`。

## 背景
前任务把臃肿的开发目录收敛成一个 WorkBuddy skill，声称已达交付标准。你的职责是**独立核实**，不是重新开发。

## 要做的事
1. 读 `加硬表识别/SKILL.md`、`加硬表识别/scripts/recognize.py`、`加硬表识别/scripts/abbr_map.py`、`加硬表识别/data/golden.json`、`加硬表识别/data/加工名称缩写.csv`，确认 skill 是自洽的、能被一个没看过项目的人按 SKILL.md 用起来。
2. 跑金标准自检：在 `加硬表识别/` 目录下，用带 openpyxl 的 Python（本机可用：`C:/Users/Administrator/.dsh/dsh-runtimes/dsh-next-primary-runtime/dependencies/python/python.exe`，并把 `F:/WorkSpace/镀膜加硬/_pkgs` 加入 sys.path 或设环境变量 `DSH_OCR_PKGS=F:/WorkSpace/镀膜加硬/_pkgs`）执行 `python scripts/recognize.py --selftest`，确认 60/60 通过。**不要修改任何代码**；若因环境/临时目录权限报错，换一个可写 TMP 目录重试，如实记录。
3. 核对交付约束（来自 `dsh_skill_prompt.md` 第 7 节）：skill 目录内文件 ≤5 个、总大小 <1MB、不含 all_data.json/测试集/output 快照/exe/zip 等开发残留。逐条给出 PASS/FAIL。
4. 读 `状态与方案.md` 与 `dsh_skill_prompt.md`，确认 SKILL.md 的触发条件、输入输出、依赖路径写得清楚。

## 红线
- **只读**：不得修改 skill 目录内任何文件，不得改 golden.json。
- 不要跑全量 41 张照片的端到端识别（耗时且会写文件）；只读验证 + selftest 即可。
- 不要把 OCR 模型/_pkgs 算进 skill 大小（它是外置依赖）。

## 交付物（报告给协调者）
一份简短报告，用表格列出：selftest 结果（真实数字）、5 项验收约束的 PASS/FAIL、发现的缺口（如有）、以及一句话结论「skill 现在能否交付」。若发现 FAIL，指出具体文件和原因，但不要动手修。
