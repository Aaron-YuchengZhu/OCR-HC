# OCR-HC 准确率优化实验（第一阶段：环境 + 基线）

目标：在**不碰生产代码/数据/EXE/输出格式**的前提下，实验化验证 OCR 表识别准确率优化。项目根 `F:/WorkSpace/镀膜加硬/OCR-HC` 是唯一可写目录。

## 红线（务必先读）

- **绝对不改**：`production/加硬表识别/scripts/`（recognize.py、abbr_map.py、day_rules.py、selftest_newrules.py）、`production/加硬表识别/data/golden.json`、`data/reference/golden/` 下三份表、`_pkgs/`、`runs/production/`、EXE、Skill、输出 Excel 格式。
- **不复制 OCR 模型**：一律用 `_pkgs/rapidocr/models/PP-OCRv6_rec_small.onnx`（及同目录 det/cls）。
- **不提交 Git**：原始图片、Golden、Notebook 输出一律不进版本库；不 `git add`、不 commit。
- **不打包**：Notebook 和业务数据不进 EXE。
- 导入生产代码只读：`import recognize` / `import abbr_map` 只加载词典与常量，不触发写入（已实测）。
- 所有实验调试包装函数只在 `experiments/` 下。
- 并发：另一 worker 正在改 `recognize.py`（T2 动态列定位）。**基线代码 sha256 记在 `reports/baseline.csv` 首行与 `reports/experiment_report.md`**，代码变化后基线必须重测。

## 环境（已实测可用）

venv 建在项目外（owner 要求 F: 目录不留临时/缓存/探针）：

```
C:\Users\Administrator\AppData\Local\venvs\ocr-hc-exp
解释器: C:\Users\Administrator\AppData\Local\venvs\ocr-hc-exp\Scripts\python.exe
```

- 依赖：jupyterlab 4.6.7 / ipykernel 7.4.0 / matplotlib 3.11.2 / pandas 3.0.1（生产解释器 3.12 没有 jupyter，故用独立 venv）。
- 依赖接法：venv 里仍需 `DSH_OCR_PKGS=<项目>/_pkgs`，并把 `_pkgs`、`production/加硬表识别/scripts`、`experiments/ocr_optimization`、`experiments/ocr_optimization/src` 插入 `sys.path`。这些由 `kernel_setup.py::bootstrap()` 一次搞定，**别记命令**。
- 生产解释器（建 venv 用）：`C:\Program Files\WindowsApps\OpenAI.CodexPrimaryRuntime.v26-1213-634-0_26.1213.634.0_x64__3k8sg7r9htsxt\dependencies\python\python.exe`

### Kernel

注册命令（已执行，幂等）：

```
...\venvs\ocr-hc-exp\Scripts\python.exe experiments\ocr_optimization\kernel_setup.py
```

- kernel 名：`ocr-hc-exp`
- 显示名：`Python (ocr-hc-exp)`
- 位置：用户目录 `AppData\Roaming\jupyter\kernels\ocr-hc-exp`（不写项目）

Notebook 第一个 cell 固定：

```python
from kernel_setup import bootstrap
C = bootstrap()   # 返回路径常量 dict，并配好 sys.path / DSH_OCR_PKGS
```

### 启动 / 执行

启动 Lab：

```
C:\Users\Administrator\AppData\Local\venvs\ocr-hc-exp\Scripts\python.exe -m jupyter lab experiments\ocr_optimization\notebooks
```

命令行跑 Notebook（不弹界面）：

```
...\python.exe notebooks\run_notebooks.py            # 全部 4 个
...\python.exe notebooks\run_notebooks.py 01_baseline  # 单个
```

`run_notebooks.py` 用真实 kernel 执行 nbclient，并把 Jupyter/IPython 运行时目录指到工作区 `.jupyter/`、把沙箱禁止的 Windows ACL `secure_write` 换成普通写。**在当前受限沙箱里 `jupyter nbconvert --execute` 会失败**（用户目录不可写 + `SetFileSecurityW` 被拒），所以用这个 runner；在正常环境可直接用 `jupyter nbconvert`。

另外 `kernel_setup.py::bootstrap()` 给 Jupyter kernel 的 `OutStream` 补了 `reconfigure` 空实现——生产 `recognize.py:12` import 时会调 `sys.stdout.reconfigure`，kernel 里没有该方法。仅实验侧 shim，不改生产代码、不触发写入。

跑基线（A 生产路线，约 98s，落盘每格 crop）：

```
cd experiments\ocr_optimization
...\python.exe src\run_baseline.py
# 或 --fast 不存 crop 图
```

## 目录说明

```
experiments/ocr_optimization/
  README.md          本文件
  config.yaml        图片根/金标准/脚本/依赖/模型/输出/随机种子
  kernel_setup.py    bootstrap() + kernel 注册
  .gitignore         data/artifacts/ 等产物排除
  notebooks/         01~04 四个 notebook（01 已跑通基线）
  src/
    image_variants.py   A~G 七种纯函数预处理（BGR 入 -> BGR 出）
    crop_analysis.py    网格/切分/坐标/bbox/tight_crop/red_clean
    recognition_lab.py  只读包装生产取格，落盘每格全部视图+真值
    evaluation.py       准确率/CER/整行完全正确率
    run_baseline.py     A 基线 CLI
    write_reports.py    生成 comparison/error_analysis/report
  data/
    README.md          原始图片与 Golden 不在本目录、不提交 Git
    artifacts/         逐格 crop/tight/red PNG（.gitignore）
  reports/
    baseline.csv       每格一行 + 首行 sha256 + 口径
    baseline_records.json / baseline_metrics.json
    comparison.csv     A~G 对照表头 + 基线 A
    error_analysis.csv 基线错误 + 视图证据
    experiment_report.md
```

## 口径（两套真值并列，不得只报一个）

- **strict（严格）**：对 `production/加硬表识别/data/golden.json` 的 `expect` **逐字相等**，即 `recognize.py --selftest` 口径；文本逐字、数字 `|差| < 0.01`。分母 = golden.json 有值格。
- **norm（归一 = 业务真值）**：真值取自 `data/reference/golden/11月加硬生产记录表.xlsx` 的 `sheet27`（11/27 夜班 E 组块，行 129..145），比较前**仅做**「去连字符 + 去空格 + 大小写归一」，**不做语义替换/同义词合并/不把 PSHHT 映射成 PSH-HT**。分母 = 业务表该格非空。加载逻辑见 `src/business_truth.py`。
  - 列映射：订单编号=B、镜片种类=C、加工要求=E、新片投产=F、返工投产=G、旋涂=J、打底=K、加硬合格=M、垃圾点=O、加硬报废=Q、返工退膜=R、留片=S、送一部事检不良=T；成品行 r → 行 r+124。
- **关键结论**：strict 99/102 = **97.06%** 只是对 golden.json 的分数；对业务真值 norm 只有 **64/101 = 63.4%**（含占位符等价约 75%），整行完全正确 **0/17**。`golden.json` 作为 ground truth 不可靠（与业务表 51 个文本格中 38 格逐字不一致，自身还漏纠了成品行 6 的 `7005` vs 业务 `70.5`）。详见 `reports/experiment_report.md`「基线可信度」。
- 业务 miss 分三类：占位符等价 12 / 规范值口径分歧 21 / 真错 4。
- CER、整行完全正确率 strict/norm 各算一套；所有指标写入 `reports/baseline.csv`（`hit_strict`/`hit_norm` 列）、`comparison.csv`、`error_analysis.csv`、`experiment_report.md`。

## Golden 行对应（已核实）

`expect.text` 17 行 = 成品行 5..21 = `sheet.row` k=1..17 = 图中前 17 条数据行（grid_i 1..17）。逐行对上，无错位。`expect.num` 5 处订正值按成品行号 + 1-based 列号覆盖 sheet。详见 `reports/experiment_report.md`。
