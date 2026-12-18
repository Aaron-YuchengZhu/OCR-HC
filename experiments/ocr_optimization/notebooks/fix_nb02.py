# -*- coding: utf-8 -*-
import json
from pathlib import Path
p = Path(__file__).resolve().parent / "02_preprocessing.ipynb"
nb = json.loads(p.read_text(encoding="utf-8"))
new_src = """rec = R.load_rec()
from src import recognition_lab as lab
rows = []
for name in iv.VARIANTS:
    v = iv.apply(name, crop)
    texts, confs = [], []
    for b in R._views(v):
        txt, conf, _ = lab._ocr(rec, b)   # 用已测过的包装：TextRecOutput.txts/scores
        texts.append(txt)
        confs.append(round(conf, 3))
    rows.append((name, texts, confs))
for r in rows:
    print(r)
""".splitlines(keepends=True)
nb["cells"][3]["source"] = new_src
p.write_text(json.dumps(nb, ensure_ascii=False, indent=1), encoding="utf-8")
print("fixed nb02 cell 3")
