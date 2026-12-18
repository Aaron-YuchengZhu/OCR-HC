# -*- coding: utf-8 -*-
import json
from pathlib import Path
p = Path(__file__).resolve().parent / "04_golden_evaluation.ipynb"
nb = json.loads(p.read_text(encoding="utf-8"))
# 最后一个 code cell 原本误写 df(238行) 覆盖了 write_reports.py 生成的详细错误表；
# 改成读取并展示正确产物。
nb["cells"][4]["source"] = """# 详细错误表由 src/write_reports.py 生成（含视图证据 + 分类），这里只读取展示
bad = pd.read_csv(C['REPORTS'] / 'error_analysis.csv', encoding='utf-8-sig')
print('errors:', len(bad))
bad[['成品行', '字段', 'raw', 'final', 'golden', 'error_type']]
""".splitlines(keepends=True)
p.write_text(json.dumps(nb, ensure_ascii=False, indent=1), encoding="utf-8")
print("fixed nb04 cell 4")
