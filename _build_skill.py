# -*- coding: utf-8 -*-
"""一次性生成器：把开发脚本合并成精简 skill 目录（生成后可删）。"""
import sys, os, json, re, shutil
sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(ROOT, "加硬表识别")
SCRIPTS = os.path.join(SKILL, "scripts")
DATA = os.path.join(SKILL, "data")
os.makedirs(SCRIPTS, exist_ok=True)
os.makedirs(DATA, exist_ok=True)

def read(n):
    return open(os.path.join(ROOT, n), encoding="utf-8").read()

def slice_between(src, start, end):
    i = src.index(start)
    j = src.index(end, i)
    return src[i:j]

hc = read("hard_check.py")
fm = read("field_match.py")
dr = read("daily_review.py")
bf = read("build_final.py")

hc_core = slice_between(hc, "COLS = [", "def selftest():")
fm_mh = slice_between(fm, "def match_header(", "def selftest():")
dr_core = slice_between(dr, "PROFILES = {", "def suspect(")
bf_core = slice_between(bf, "THIN = Side(", "def main():")

# 去模块前缀（合并后同一命名空间）；\b 边界避免把 hdr.get 误伤成 hget
dr_core = re.sub(r"\bhc\.", "", dr_core)
bf_core = re.sub(r"\bhc\.", "", bf_core)
bf_core = re.sub(r"\bdr\.", "", bf_core)

preamble = '''# -*- coding: utf-8 -*-
"""加硬表识别 skill 入口：手写表单照片/目录 -> 成品 Excel（1:1 复刻版式）。

用法:
    python recognize.py [照片目录] [输出目录]
    python recognize.py --selftest          # 金标准 60 项自检

依赖（外置，不随 skill 分发）：rapidocr / onnxruntime / opencv-python / numpy / openpyxl
    默认从环境变量 DSH_OCR_PKGS 指向的目录加载。
"""
import sys, os, json, glob, re, csv, tempfile
sys.stdout.reconfigure(encoding="utf-8")

_PKGS = os.environ.get("DSH_OCR_PKGS") or r"F:/WorkSpace/镀膜加硬/_pkgs"
sys.path.insert(0, _PKGS)
import numpy as np, cv2
from rapidocr import RapidOCR
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
from openpyxl.comments import Comment
import abbr_map as am

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")
ABBR_CSV = os.path.join(DATA, "加工名称缩写.csv")
GOLDEN = os.path.join(DATA, "golden.json")

'''

main_code = '''
# ---------- 入口 ----------
def _jdefault(o):
    if isinstance(o, np.floating):
        return float(o)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return str(o)


def run(src, out):
    global OUT, DIRS
    OUT = out
    DIRS = {k: os.path.join(out, k) for k in
            ("加硬生产记录表", "检验日报表", "检验日报表汇总")}
    for d in DIRS.values():
        os.makedirs(d, exist_ok=True)

    rec = load_rec()
    cats = load_abbr()
    page_det = RapidOCR(params={"Global.log_level": "error"})
    data = {"hard": [], "daily": [], "summary": []}

    for f in sorted(glob.glob(os.path.join(src, "加硬生产记录表", "*.jpg"))):
        img = imread_u(f)
        hr = page_det(img[:img.shape[0] // 8])
        hdr_text = " ".join(hr.txts) if hr else ""
        d = extract(f, rec, cats)
        if "rows" in d:
            d["checks"] = check_arithmetic(d["rows"])
        d["header_text"] = hdr_text
        d["header"] = {k: {"v": v[0], "conf": v[1]}
                       for k, v in match_header(hdr_text).items()}
        d["file"] = os.path.basename(f)
        data["hard"].append(d)
        print("hard  %s rows=%d" % (d["file"], len(d.get("rows", []))), flush=True)

    for f in sorted(glob.glob(os.path.join(src, "检验日报表", "*.jpg"))):
        d = dr_extract(f, rec)
        if "rows" in d:
            d["checks"] = dr_check(d["rows"], d["kind"])
        d["file"] = os.path.basename(f)
        data["daily"].append(d)
        print("daily %s rows=%d" % (d["file"], len(d.get("rows", []))), flush=True)

    for f in sorted(glob.glob(os.path.join(src, "检验日报表汇总版", "*.jpg"))):
        data["summary"].append(os.path.basename(f))

    h_total = sum(gen_hard(h)[1] for h in data["hard"])
    d_total, skipped = 0, []
    for d in data["daily"]:
        try:
            name, n = gen_daily(d)
        except PermissionError:
            skipped.append(os.path.splitext(d["file"])[0] + ".xlsx（文件被占用）")
            continue
        d_total += n
    suminfo = gen_summary(data)
    hard_bad, daily_bad = gen_checklist(data)
    gen_report(data, {"hard_bad": hard_bad, "daily_bad": daily_bad,
                      "sum_rows": sum(x[1] for x in suminfo),
                      "h_rows": h_total, "d_rows": d_total, "skipped": skipped,
                      "sum_empty": [n for n, c in suminfo if c == 0]})
    print("DONE hard=%d daily=%d summary=%d hard_bad=%d daily_bad=%d skipped=%s" %
          (h_total, d_total, len(data["summary"]), hard_bad, daily_bad, skipped))


def selftest():
    """金标准 60 项：用内置的 1127夜班 OCR 输入重建成品表后逐格比对。"""
    g = json.load(open(GOLDEN, encoding="utf-8"))
    with tempfile.TemporaryDirectory() as td:
        run_input = {"hard": [g["sheet"]], "daily": [], "summary": []}
        # 只生成加硬表，不改全局输出目录
        globals()["OUT"] = td
        globals()["DIRS"] = {k: os.path.join(td, k) for k in
                             ("加硬生产记录表", "检验日报表", "检验日报表汇总")}
        for d in DIRS.values():
            os.makedirs(d, exist_ok=True)
        gen_hard(g["sheet"])
        from openpyxl import load_workbook
        ws = load_workbook(os.path.join(DIRS["加硬生产记录表"],
                                        g["sheet"]["file"].replace(".jpg", ".xlsx"))).active
    ok = []
    for i, (go, gl, gr) in enumerate(g["expect"]["text"]):
        r = i + 5
        for name, a, b in zip(("订单", "镜片", "加工"),
                              (ws.cell(r, 1).value, ws.cell(r, 2).value, ws.cell(r, 3).value),
                              (go, gl, gr)):
            ok.append((str(a) == str(b), "行%d %s 得[%s] 期[%s]" % (r, name, a, b)))
    for r, cols in g["expect"]["num"].items():
        for c, exp in cols.items():
            got = ws.cell(int(r), int(c)).value
            good = (got is None and exp is None) or (
                got is not None and exp is not None and abs(float(got) - float(exp)) < 0.01)
            ok.append((good, "行%s 列%s 得[%s] 期[%s]" % (r, c, got, exp)))
    for addr, exp in g["expect"]["header"].items():
        got = ws[addr].value
        ok.append((str(got) == exp, "表头 %s 得[%s] 期[%s]" % (addr, got, exp)))
    passed = sum(1 for good, _ in ok if good)
    print("Golden %d/%d 通过" % (passed, len(ok)))
    for good, msg in ok:
        if not good:
            print("  ✗", msg)
    return passed == len(ok)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(0 if selftest() else 1)
    src = sys.argv[1] if len(sys.argv) > 1 else \\
          os.environ.get("OCR_SRC") or os.path.join(os.getcwd(), "源素材", "手写生产表")
    out = sys.argv[2] if len(sys.argv) > 2 else \\
          os.environ.get("OCR_OUT") or os.path.join(os.getcwd(), "output")
    run(src, out)
'''

recognize = preamble + hc_core + "\n" + fm_mh + "\n" + dr_core + "\n" + bf_core + main_code
# 日报提取/校验重命名，避免与 add hard 表的 extract/check_arithmetic 混淆
recognize = recognize.replace("def extract(path, rec):\n    img = imread_u(path)\n    kind = \"B\"",
                              "def dr_extract(path, rec):\n    img = imread_u(path)\n    kind = \"B\"")
recognize = recognize.replace("def check(rows, kind):", "def dr_check(rows, kind):")
open(os.path.join(SCRIPTS, "recognize.py"), "w", encoding="utf-8").write(recognize)

# abbr_map：改数据路径指向 skill/data
amap = read("abbr_map.py")
amap = amap.replace('ROOT = os.path.dirname(os.path.abspath(__file__))',
                    'ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")')
open(os.path.join(SCRIPTS, "abbr_map.py"), "w", encoding="utf-8").write(amap)
shutil.copy(os.path.join(ROOT, "加工名称缩写.csv"), os.path.join(DATA, "加工名称缩写.csv"))

# golden.json：金标准 + 1127夜班 OCR 输入（17 行），自检自包含
gc = read("golden_check.py")
def const(name):
    i = gc.index(name + " = ") + len(name + " = ")
    open_ch, close_ch =("[", "]") if gc[i] == "[" else ("{", "}")
    depth, j = 0, i
    while j < len(gc):
        if gc[j] == open_ch:
            depth += 1
        elif gc[j] == close_ch:
            depth -= 1
            if depth == 0:
                break
        j += 1
    return eval(gc[i:j + 1])
all_data = json.load(open(os.path.join(ROOT, "all_data.json"), encoding="utf-8"))
sheet = next(h for h in all_data["hard"] if h["file"] == "生产记录表1127夜班.jpg")
sheet = {"file": sheet["file"],
         "header": {"班组": {"v": "E"}, "班次": {"v": "夜"},
                    "记录人": {"v": "邵洪强"}, "日期": {"v": "11.27"}},
         "rows": [r for r in sheet["rows"] if r["row"] <= 17],
         "checks": []}
golden = {"sheet": sheet,
          "expect": {"text": const("GOLD_TEXT"), "num": const("GOLD_NUM"),
                     "header": const("GOLD_HEADER")}}
json.dump(golden, open(os.path.join(DATA, "golden.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("SKILL built:", SKILL)
print("files:", sorted(os.listdir(SCRIPTS)), sorted(os.listdir(DATA)))
print("recognize.py lines:", recognize.count("\n"))
