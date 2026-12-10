# 「加硬表识别」精简 skill 交付验证报告（只读）

验证者：Worker（独立核实，未修改 skill 目录内任何文件）
验证时间：2026-12-09
被验对象：`F:/WorkSpace/镀膜加硬/加硬表识别/`
依据：`F:/WorkSpace/镀膜加硬/dsh_skill_prompt.md` 第 7 节、`状态与方案.md`

## 1. 金标准自检（真实结果）

| 项 | 结果 |
| --- | --- |
| 命令 | `python scripts/recognize.py --selftest`（cwd = 加硬表识别/） |
| Python | `C:/Users/Administrator/.dsh/dsh-runtimes/dsh-next-primary-runtime/dependencies/python/python.exe`（3.12.14） |
| 依赖 | `DSH_OCR_PKGS=F:/WorkSpace/镀膜加硬/_pkgs` |
| **输出** | **`Golden 60/60 通过`，EXIT=0** |

环境记录：首次用自建 TMP（`_verify_tmp`）时，沙箱报 `PermissionError: [WinError 5] 拒绝访问` 于 `os.makedirs(d)` 的中文子目录；改用默认系统 TMP 并提升权限后通过。该临时目录已清理，自检脚本未改动。自检实现（`recognize.py:1196-1232`）逐格比对生成的 xlsx：17 行 ×3 文本列 = 51 项 + 5 项数字 + 4 项表头 = 60 项，计数逻辑与声明一致。

## 2. 交付约束逐条 PASS/FAIL（dsh_skill_prompt.md §7）

| # | 约束 | 判定 | 证据 / 原因 |
| --- | --- | --- | --- |
| 1 | 目录内文件 ≤5 个，总大小 <1MB | **FAIL（文件数）/ PASS（大小）** | 实际 **6 个源文件**：`SKILL.md`、`scripts/recognize.py`、`scripts/abbr_map.py`、`data/golden.json`、`data/加工名称缩写.csv`、`data/素材库_精简.json`。合计 157,187 B ≈ **153 KB**（不含外置 `_pkgs`），远低于 1MB。另有一个非源码残留 `scripts/__pycache__/abbr_map.cpython-312.pyc`（11,940 B，非本次验证产生），连它算共 7 个文件 / 165 KB。 |
| 2 | SKILL.md 能让新人看懂：触发/输入/输出/依赖 | **PASS** | frontmatter description + `## 何时触发` 三类照片场景；`## 输入` 三种子目录；`## 输出` 五个产物及含义；`## 用法` 给出命令与依赖清单及 `DSH_OCR_PKGS` 默认路径 `F:/WorkSpace/镀膜加硬/_pkgs`；`## 文件用途` 表逐文件说明。 |
| 3 | 金标准 60/60 | **PASS** | 实测 `Golden 60/60 通过`，EXIT=0（见第 1 节）。 |
| 4 | 三类表单各跑一张，Excel 能打开/版式像/数字不乱 | **未验证（N/V，红线排除）** | 任务红线明确“不要跑全量端到端识别（耗时且写文件）；只读验证 + selftest 即可”。selftest 只覆盖加硬表一张。`状态与方案.md:69` 自述端到端 11 张跑通（加硬40行/日报175行），本次未独立复核。 |
| 5 | 无 all_data.json / 测试集 / output 快照 / exe / zip 等残留 | **PASS（列举项）/ 注意** | skill 目录内无上述任何文件；唯一额外文件是 `scripts/__pycache__/*.pyc`（编译缓存，建议交付前删除，未动手）。 |

## 3. 发现的缺口

1. **文件数超限（硬指标 FAIL）**：6 个源文件 > 上限 5。超限项是 `data/素材库_精简.json`（62,366 B）。注意 `dsh_skill_prompt.md` §2 的目标目录结构本身列了 6 个文件（含它），与 §7 的“≤5”自相矛盾；`状态与方案.md:65` 又声称“5 文件 / 90KB”，与实际 6 文件 / 153KB 不符。
2. **`__pycache__` 残留**：`加硬表识别/scripts/__pycache__/abbr_map.cpython-312.pyc` 属开发残留，使实际文件数变成 7。
3. **库文件与代码脱节（非阻断）**：`data/素材库_精简.json` 未被 `recognize.py` / `abbr_map.py` 任何代码加载（grep 零命中），仅作 SKILL.md 里给人看的手写还原参考；它正是超限的那一个文件，删它可满足 ≤5 但会削弱潦草前缀还原依据——按红线未改动。
4. **§7 第 4 条未被独立验证**：端到端三类表单各一张未跑（红线排除），实际交付质量在日报版式/数字上仍缺一次独立确认。

## 4. 一句话结论

**暂不能无条件交付**：金标准 60/60 与 SKILL.md 可读性均达标，但“文件 ≤5”硬指标 FAIL（6 个源文件 + 1 个 pyc 残留），需协调者决定——删除/外置 `素材库_精简.json` 以达标，还是按 §2 的 6 文件结构修订验收口径；§7 第 4 条端到端验证本次未做。
