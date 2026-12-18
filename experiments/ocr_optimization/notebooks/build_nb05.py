# -*- coding: utf-8 -*-
"""构建 notebooks/third_round_analysis.ipynb（真实可跑的第三轮分析）。"""
from pathlib import Path
import nbformat as nbf

HERE = Path(__file__).resolve().parents[1]

cells = []
def md(t): cells.append(nbf.v4.new_markdown_cell(t.strip()))
def code(t): cells.append(nbf.v4.new_code_cell(t.strip()))

md("""
# OCR-HC 第三轮优化实验 · 业务约束驱动的字段解析

> 全程只读 `reports/baseline_records.json` + `reports/baseline.csv`，**不重跑任何 OCR**。
> 真值 = 业务表 sheet27 + owner 覆盖层（`business_truth.load_business_truth`）。
> 本 notebook 依次演示：数量候选、订单闭集、镜片守卫、加工短码、统一分派、101 格回归、1128 候选。
""")

code("""
from pathlib import Path
import sys
HERE = Path.cwd().parent if Path.cwd().name == 'notebooks' else Path.cwd()
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap
C = bootstrap()
print('bootstrap OK; REPORTS =', C['REPORTS'])
""")

md("## 1. 六个策略模块自自检（全部 assert 无异常即通过）")

code("""
import subprocess
mods = ['quantity_inference', 'quantity_validation', 'order_match',
        'lens_parser', 'process_match', 'dispatcher']
py = sys.executable
for m in mods:
    import os
    r = subprocess.run([py, str(HERE / 'src' / 'field_strategies' / (m + '.py'))],
                       capture_output=True, text=True, encoding='utf-8', errors='replace',
                       env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    tag = 'PASS' if r.returncode == 0 else 'FAIL'
    print(tag, m, '|', (r.stdout or r.stderr).strip().splitlines()[-1][:90])
    assert r.returncode == 0, (m, r.stderr[-500:])
""")

md("## 2. 数量候选：行6 / 行7（只产候选，不改原值）")

code("""
from src.field_strategies import quantity_inference as qi
v6 = {'view_0':'7005','view_1':'7005','view_2':'27005',
      'tight_view_0':'7OD5','tight_view_1':'7OD5','tight_view_2':'7005'}
r6 = qi.infer_quantity(7005.0, raw_ocr='7005', views=v6, reference_values=[82,16.5,6,47.5])
v7 = {'view_0':'16.5','view_1':'16.5','view_2':'163.5',
      'tight_view_0':'16.5','tight_view_1':'16.5','tight_view_2':'163.5'}
r7 = qi.infer_quantity(16.5, raw_ocr='16.5', views=v7, reference_values=[82,7005,6])
print('行6 base/raw =', r6['base'], '/', r6['raw_ocr'], '候选 =',
      [(c['value'], c['rule']) for c in r6['candidates']][:5])
print('行7 base/raw =', r7['base'], '/', r7['raw_ocr'], '候选 =',
      [(c['value'], c['rule']) for c in r7['candidates']])
assert 70.5 in [c['value'] for c in r6['candidates']]
assert 163.5 in [c['value'] for c in r7['candidates']]
assert r6['recommended'] is None and r7['recommended'] is None
""")

md("## 3. 101 格回归：独立 / 组合两口径")

code("""
import json
ev = json.load(open(C['ARTIFACTS'] / 'third_round' / 'evaluation_1127.json', encoding='utf-8'))
for mode, m in [('independent', ev['independent']), ('combined', ev['combined'])]:
    print('%-12s 命中 %d->%d | 新增 %d | 误纠 %d | 推荐 %d | 复核 %d | 未解析 %d' %
          (mode, m['baseline_hits'], m['strategy_hits'], m['new_corrections'],
           m['false_corrections'], m['recommended'], m['manual_review'], m['unresolved']))
    assert m['false_corrections'] == 0
    assert m['baseline_hits'] == 66 and m['strategy_hits'] == 73
""")

md("## 4. 加工要求：膜系族守卫（防雾膜 != 防滑膜）")

code("""
from src.field_strategies import process_match as pm
rep = pm.evaluate_process()
print('加工要求 17 行: %d->%d 新增 %d 误纠 %d 建议迁移=%s' %
      (rep['baseline_hits'], rep['strategy_hits'], rep['new_corrections'],
       rep['false_corrections'], rep['recommend_migrate']))
print('族:', {v: pm.family_of(v) for v in ('PEMI','PSHHT','SHHT')})
assert rep['false_corrections'] == 0 and rep['new_corrections'] == 4
""")

md("## 5. 1128 独立图：只产候选，不评价准确率")

code("""
import csv
with open(C['REPORTS'] / 'second_image_candidate_review.csv', encoding='utf-8-sig') as f:
    review = list(csv.DictReader(f))
cand = [r for r in review if r['has_candidate'] == '1']
print('1128 候选 %d / %d 格；truth_status 全为待人工标注: %s' %
      (len(cand), len(review), set(r['truth_status'] for r in review)))
assert len(review) == 336 and len(cand) == 73
assert all(r['truth_status'] == '待人工标注' for r in review)
""")

nb = nbf.v4.new_notebook(cells=cells)
nb.metadata = {
    'kernelspec': {'display_name': 'ocr-hc-exp', 'language': 'python', 'name': 'ocr-hc-exp'},
    'language_info': {'name': 'python', 'version': '3.11'},
}
out = HERE / 'notebooks' / 'third_round_analysis.ipynb'
nbf.write(nb, str(out))
print('built', out, 'cells=', len(cells))
