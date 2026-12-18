# -*- coding: utf-8 -*-
"""一次性生成器：产出 01~04 四个 notebook 骨架（基线部分已跑通）。"""
import json
from pathlib import Path

NB = Path(__file__).resolve().parent


def mk(cells):
    return {
        "cells": [{"cell_type": t, "metadata": {}, "source": s.splitlines(keepends=True),
                   **({"outputs": [], "execution_count": None} if t == "code" else {})}
                  for t, s in cells],
        "metadata": {
            "kernelspec": {"display_name": "Python (ocr-hc-exp)", "language": "python", "name": "ocr-hc-exp"},
            "language_info": {"name": "python", "version": "3.12"},
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }


BOOT = """# -*- coding: utf-8 -*-
import sys
from pathlib import Path
HERE = Path.cwd().parent if Path.cwd().name == "notebooks" else Path.cwd()
sys.path.insert(0, str(HERE)) if str(HERE) not in sys.path else None
from kernel_setup import bootstrap
C = bootstrap()
print("kernel:", sys.executable)
print("reports:", C['REPORTS'], "artifacts:", C['ARTIFACTS'])
"""

# 01 baseline —— 复用已跑通产物，展示指标
n01 = mk([
    ("markdown", "# 01 基线（生产 A 路线）\n生产 recognize 的 A 路线：原图切格 -> cell_text(三视图+紧裁) -> abbr_map 规范化 -> 双真值对账。\n`reports/baseline.csv` 由 `python src/run_baseline.py` 从已落盘的 `baseline_records.json` 重算（不重跑 OCR）。"),
    ("code", BOOT),
    ("code", "import json\nm = json.loads((C['REPORTS'] / 'baseline_metrics.json').read_text(encoding='utf-8'))\nv = m['versions']\ns, n = m['strict'], m['norm']\nprint('BASELINE sha256: recognize=%s ... abbr_map=%s ...' % (v['recognize.py'][:12], v['abbr_map.py'][:12]))\nfor tag, x in [('STRICT(vs golden.json逐字)', s), ('NORM(vs sheet27业务真值,归一)', n)]:\n    print('%s total=%d hit=%d accuracy=%.4f CER=%.4f(%d/%d) rows=%d full=%d full_rate=%.4f' % (\n        tag, x['total'], x['hit'], x['accuracy'], x['cer'], x['cer_dist'], x['cer_len'],\n        x['rows'], x['full_rows'], x['full_row_rate']))\nprint('business source:', m.get('business_source'))\nprint('miss classification:', m['classification']['counts'])\nprint('per-field strict:', json.dumps(s['per_field'], ensure_ascii=False))\nprint('per-field norm:  ', json.dumps(n['per_field'], ensure_ascii=False))"),
    ("code", "import pandas as pd\ndf = pd.read_csv(C['REPORTS'] / 'baseline.csv', encoding='utf-8-sig', comment='#', skiprows=1)\nprint('shape:', df.shape, 'columns:', list(df.columns))\ndf.head(8)"),
    ("markdown", "## Golden 行对应\n`expect.text` 17 行 = 成品行 5..21 = grid_i 1..17（生产前 17 行，过滤尾部空行）。\n`expect.num` 5 处订正值优先于 `sheet.rows[].cells[].num`；其余数字格真值取 sheet。"),
])

# 02 preprocessing —— A~G 变体对照框架
n02 = mk([
    ("markdown", "# 02 预处理 A~G 横向对照\n同一 crop 上独立跑 7 种预处理（不叠加），喂同一 RapidOCR rec 比较文本与置信度。\nA=原样（生产基线），B=CLAHE，C=自适应阈值，D=放大，E=中值滤波，F=红字清除，G=紧裁。"),
    ("code", BOOT),
    ("code", "import cv2, recognize as R\nfrom src import image_variants as iv\nimg = R.imread_u(str(C['IMAGE']))\nys, xs0 = R.lines_v2(img)\nxs, _, _ = R.fix_lines(xs0)\ncrop = img[ys[1]+3:ys[2]-3, xs[0]+3:xs[1]-3]\nprint('crop shape:', crop.shape)"),
    ("code", "rec = R.load_rec()\nrows = []\nfor name in iv.VARIANTS:\n    v = iv.apply(name, crop)\n    texts, pairs = [], []\n    for b in R._views(v):\n        res = rec(b)   # TextRecOutput：txts / scores 两个属性\n        txts, scores = getattr(res, 'txts', None), getattr(res, 'scores', None)\n        txt = ''.join(str(t) for t in txts) if txts else ''\n        conf = round(max(scores), 3) if scores else 0.0\n        texts.append(txt); pairs.append(conf)\n    rows.append((name, texts, pairs))\nfor r in rows:\n    print(r)"),
    ("markdown", "下一步：把变体套到全部 208 格，与 Golden 对照；`comparison.csv` 预留了表头。"),
])

# 03 recognition —— 包装函数 / 取格逻辑
n03 = mk([
    ("markdown", "# 03 识别策略\n`recognition_lab.py` 包装生产取格逻辑，单遍 OCR 每格落盘 6 个视图（3 原 crop + 3 紧裁）、raw/conf/agree、abbr_map 结果与 Golden 真值。\n本阶段只跑 A 基线；多视图择优/投票/字段约束留到第二阶段。"),
    ("code", BOOT),
    ("code", "import json\nfrom src import recognition_lab as lab\ng = json.loads(C['GOLDEN'].read_text(encoding='utf-8'))\nidx = lab.golden_truth_index(g)\nprint('golden rows:', len(idx), 'sample row 5:', idx[5])"),
    ("code", "import pandas as pd\ndf = pd.read_csv(C['REPORTS'] / 'baseline.csv', encoding='utf-8-sig', comment='#', skiprows=1)\nprint('records:', len(df), 'cells:', df['grid_i'].nunique(), 'rows:', df['成品行'].nunique())\ndf.groupby('字段').size()"),
    ("markdown", "产物：`data/artifacts/crops/*.png` 与 `baseline_records.json`（含每格全部视图与原始识别文本）。artifacts 已 .gitignore，不进 Git。"),
])

# 04 golden evaluation —— 指标与错误
n04 = mk([
    ("markdown", "# 04 Golden 评估\n准确率 / 各字段准确率 / CER / 整行完全正确率，strict（vs golden.json 逐字，selftest 口径）与 norm（vs 业务表 sheet27 E组块，仅去连字符+空格+小写）并列。\n**关键**：97.06% 是对 golden.json 的分数；对业务真值只有 63.4%，详见 experiment_report.md 的「基线可信度」小节。"),
    ("code", BOOT),
    ("code", "import json\nm = json.loads((C['REPORTS'] / 'baseline_metrics.json').read_text(encoding='utf-8'))\nfor tag, k in [('STRICT', 'strict'), ('NORM', 'norm')]:\n    x = m[k]\n    print('%s accuracy=%.4f CER=%.4f(%d/%d) full_row_rate=%.4f(%d/%d)' % (\n        tag, x['accuracy'], x['cer'], x['cer_dist'], x['cer_len'],\n        x['full_row_rate'], x['full_rows'], x['rows']))\n    print('  per-field:', json.dumps(x['per_field'], ensure_ascii=False))"),
    ("code", "import pandas as pd\ndf = pd.read_csv(C['REPORTS'] / 'baseline.csv', encoding='utf-8-sig', comment='#', skiprows=1)\nbad = df[(df['hit_strict'] == 'N') | (df['hit_norm'] == 'N')][['成品行','grid_j','字段','raw','final','golden','business','hit_strict','hit_norm']]\nprint('业务 miss 格数:', len(bad))\nbad.head(20)"),
    ("code", "m2 = json.loads((C['REPORTS'] / 'baseline_metrics.json').read_text(encoding='utf-8'))\ncls = m2['classification']['counts']\nprint('业务 miss 分类:', cls)\nprint('真错明细:')\nfor it in m2['classification']['items']['real_error']:\n    print('  成品行%s %s final=%s business=%s golden=%s' % (it['row'],it['field'],it['final'],it['business'],it['golden']))"),
])

for name, nb in [("01_baseline.ipynb", n01), ("02_preprocessing.ipynb", n02),
                 ("03_recognition.ipynb", n03), ("04_golden_evaluation.ipynb", n04)]:
    (NB / name).write_text(json.dumps(nb, ensure_ascii=False, indent=1), encoding="utf-8")
    print("built", name)
