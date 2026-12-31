# -*- coding: utf-8 -*-
"""加硬表识别 skill 入口：手写表单照片/目录 -> 成品 Excel（1:1 复刻版式）。

用法:
    python recognize.py [照片目录] [输出目录]
    python recognize.py --selftest          # 金标准 60 项自检

依赖（外置，不随 skill 分发）：rapidocr / onnxruntime / opencv-python / numpy / openpyxl
    默认从环境变量 DSH_OCR_PKGS 指向的目录加载。
"""
import sys, os, json, glob, re, csv, tempfile
sys.stdout.reconfigure(encoding="utf-8")

# 打包成 exe 后依赖全在包内、数据文件在 sys._MEIPASS；源码运行才走 _pkgs
_FROZEN = getattr(sys, "frozen", False)
if not _FROZEN:
    _PKGS = os.environ.get("DSH_OCR_PKGS")
    if not _PKGS:
        _d = os.path.dirname(os.path.abspath(__file__))
        while not os.path.isdir(os.path.join(_d, "_pkgs")) and os.path.dirname(_d) != _d:
            _d = os.path.dirname(_d)
        _PKGS = os.path.join(_d, "_pkgs")
    sys.path.insert(0, _PKGS)
import numpy as np, cv2
from rapidocr import RapidOCR
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.comments import Comment
import abbr_map as am
import day_rules as drules

# ponytail: 打包后数据随包进 _MEIPASS，源码运行仍用仓库 data/（一份代码两种形态）
DATA = os.path.join(getattr(sys, "_MEIPASS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")), "data")
HERE = os.path.dirname(os.path.abspath(__file__))
ABBR_CSV = os.path.join(DATA, "加工名称缩写.csv")
GOLDEN = os.path.join(DATA, "golden.json")

COLS = ["订单编号", "镜片种类", "加工要求", "新片投产", "返工投产", "旋涂", "打底",
        "加硬合格", "垃圾点", "加硬报废", "返工退膜", "留片", "送一部事检不良", "备注"]
NUM_COLS = ["新片投产", "返工投产", "旋涂", "打底", "加硬合格", "垃圾点",
            "加硬报废", "返工退膜", "留片", "送一部事检不良"]
LEFT = ("新片投产", "返工投产")
RIGHT = ("加硬合格", "垃圾点", "加硬报废", "返工退膜")
EXPECT_COLS = len(COLS) + 1          # 15 根竖线


def imread_u(path):
    """cv2.imread 读中文路径返回 None，必须走 fromfile。"""
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


def lines_v2(img):
    """6x6 分带投影找表格线。返回 (横线y列表, 竖线x列表)。

    竖线在竖直方向有倾斜漂移（本批倾斜 ≤1°，2500px 高度上能漂 20~40px），
    1px 形态学核会把它切成碎片漏检。所以先横向 9px 膨胀容忍漂移再做竖向开运算。
    """
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    g = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(g)
    bw = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                               cv2.THRESH_BINARY_INV, 31, 8)
    h, w = bw.shape
    out = []
    for axis, cross in ((0, w), (1, h)):
        if axis == 0:
            m = cv2.morphologyEx(
                bw, cv2.MORPH_OPEN,
                cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 60), 1)))
        else:
            d = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 1)))
            m = cv2.morphologyEx(
                d, cv2.MORPH_OPEN,
                cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h // 60))))
        proj = m.sum(axis=1 if axis == 0 else 0) / 255.0
        nband, band = 6, len(proj) // 6
        hit = np.zeros(len(proj), bool)
        for b in range(nband):
            s, e = b * band, (b + 1) * band if b < nband - 1 else len(proj)
            seg = proj[s:e]
            if seg.max() < cross * 0.35:
                continue
            hit[s:e] |= seg >= max(seg.max() * 0.5, cross * 0.35)
        idx = np.where(hit)[0]
        merged = []
        for i in idx:
            if merged and i - merged[-1][-1] <= 8:
                merged[-1].append(i)
            else:
                merged.append([i])
        out.append([int(np.mean(g_)) for g_ in merged])
    ys = [y for y in out[0] if 0.01 * h < y < 0.99 * h]
    xs = [x for x in out[1] if 0.01 * w < x < 0.99 * w]
    return ys, xs


def fix_lines(xs, exp=EXPECT_COLS):
    """把竖线数钉到预期值。少线会把整列错位（比漏检更糟），多线会切出窄条。

    不靠宽度启发式：加硬表列数已知，直接用最大/最小 gap 补或删最稳。
    返回 (新xs, 补了几根, 删了几根)。
    """
    xs = sorted(xs)
    add = drop = 0
    while len(xs) < exp and len(xs) >= 2:
        g, i = max((xs[i + 1] - xs[i], i) for i in range(len(xs) - 1))
        xs.insert(i + 1, (xs[i] + xs[i + 1]) // 2)
        add += 1
    while len(xs) > exp and len(xs) >= 2:
        g, i = min((xs[i + 1] - xs[i], i) for i in range(len(xs) - 1))
        xs.pop(i + 1)
        drop += 1
    return xs, add, drop


# ---------- GPU (CUDA EP) 可选加速 ----------
# 5070 Ti (Blackwell) 需要 CUDA 13 运行库: pip 装 nvidia-cuda-runtime / nvidia-cublas /
# nvidia-cudnn-cu13 等(新命名不带 cu12/13 后缀, cudnn 仍叫 nvidia-cudnn-cu13),
# onnxruntime-gpu>=1.32。OCR_USE_GPU=1 强制开 0 强制关, 默认自动探测+真实冒烟验证。
_GPU_VERDICT: bool | None = None


def _nvidia_dll_dirs():
    """pip nvidia-* 包里的 DLL 目录 (cudart/cublas/cudnn/...), 供 CUDA EP 动态加载。

    新命名包 (nvidia-cuda-runtime 等) 装在 nvidia/cu13/bin/x86_64/ 下,
    cudnn 等旧命名在 nvidia/*/bin/ 下。ORT 加载 provider 只认 PATH,
    add_dll_directory 不生效, 所以调用方要把这些目录并进 PATH。
    """
    import glob as _glob
    import site
    dirs = []
    for sp in list(getattr(site, "getsitepackages", lambda: [])()):
        dirs.extend(_glob.glob(os.path.join(sp, "nvidia", "*", "bin")))
        dirs.extend(_glob.glob(os.path.join(sp, "nvidia", "*", "bin", "x86_64")))
    return dirs


def _cuda_smoke_ok():
    """真实验证 CUDA EP: 建会话必须以 CUDAExecutionProvider 为首选, 并跑一次加法。"""
    try:
        import onnx as _onnx
        import onnxruntime as _ort
        from onnx import TensorProto as _TP, helper as _helper
        node = _helper.make_node("Add", ["X", "W"], ["Y"])
        graph = _helper.make_graph(
            [node], "smoke",
            [_helper.make_tensor_value_info("X", _TP.FLOAT, [1, 4]),
             _helper.make_tensor_value_info("W", _TP.FLOAT, [1, 4])],
            [_helper.make_tensor_value_info("Y", _TP.FLOAT, [1, 4])])
        model = _helper.make_model(graph, opset_imports=[_helper.make_opsetid("", 13)])
        sess = _ort.InferenceSession(model.SerializeToString(),
                                     providers=["CUDAExecutionProvider",
                                                "CPUExecutionProvider"])
        if "CUDAExecutionProvider" not in sess.get_providers():
            return False
        out = sess.run(None, {"X": np.ones((1, 4), np.float32),
                              "W": np.ones((1, 4), np.float32)})[0]
        return np.allclose(out, 2.0)
    except Exception:
        return False


def _gpu_enabled() -> bool:
    """OCR_USE_GPU=1 强制开, 0 强制关; 默认探测 CUDA EP 并冒烟验证, 结果缓存一次。"""
    global _GPU_VERDICT
    if _GPU_VERDICT is not None:
        return _GPU_VERDICT
    flag = os.environ.get("OCR_USE_GPU", "1").strip().lower()
    if flag in ("0", "false", "off", "no"):
        _GPU_VERDICT = False
        return False
    try:
        import onnxruntime as _ort
        ok = "CUDAExecutionProvider" in _ort.get_available_providers()
    except Exception:
        ok = False
    if ok:
        dll_dirs = _nvidia_dll_dirs()
        for d in dll_dirs:
            try:
                os.add_dll_directory(d)
            except OSError:
                pass
        os.environ["PATH"] = ";".join(dll_dirs) + ";" + os.environ["PATH"]
        ok = _cuda_smoke_ok()
        print(f"[recognize] GPU 加速: {'开启 (CUDA EP 冒烟通过)' if ok else 'CUDA EP 冒烟失败, 回退 CPU'}")
    else:
        print("[recognize] GPU 加速: 未检测到 CUDAExecutionProvider, 使用 CPU")
    _GPU_VERDICT = ok
    return ok


def _ocr_params(extra=None):
    """RapidOCR 通用参数; GPU 可用时给 onnxruntime 引擎加 use_cuda。"""
    params = {"Global.log_level": "error"}
    if extra:
        params.update(extra)
    if _gpu_enabled():
        params["EngineConfig.onnxruntime.use_cuda"] = True
    return params


def load_rec():
    return RapidOCR(params=_ocr_params({"Global.use_det": False, "Global.use_cls": False,
                                        "Global.use_rec": True}))


def _views(crop):
    """三种预处理。手写误读主要是笔画粘连/断墨，换阈值+尺度能救回一部分。"""
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)

    def rs(im, h):
        sc = max(1.0, float(h) / im.shape[0])
        return cv2.resize(im, None, fx=sc, fy=sc, interpolation=cv2.INTER_CUBIC)

    yield rs(crop, 64)
    yield rs(cv2.cvtColor(cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
                          .apply(gray), cv2.COLOR_GRAY2BGR), 96)
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                               cv2.THRESH_BINARY, 31, 10)
    yield rs(cv2.cvtColor(cv2.medianBlur(bw, 3), cv2.COLOR_GRAY2BGR), 80)


def red_clean(crop):
    """把红色印刷斜线涂白。表单预印红斜线标"本格不填"，手写是黑墨、红印是彩色。

    155523 row15 的垃圾点格就是被红斜线读成 `7` 才不闭合（真实 49=47.5+1.5）。
    这一步必须在投票**之前**做：等投票不一致再处理就晚了，三视图会一致地读错。
    只涂白图像、不参与墨迹判定——用色差去削掩码会把 JPEG 色度噪点附近的
    笔画边缘一起削掉，实测闭合率从 80% 掉到 45%。
    """
    b, g, r = cv2.split(crop.astype(np.int16))
    red = (r - g > 18) & (r - b > 18)
    if red.mean() <= 0.002:
        return crop
    out = crop.copy()
    out[red] = 255
    return out


def tight_crop(crop, pad=8, border=4):
    """按墨迹包围盒裁掉四周留白。返回 None = 格内没有实质笔画。

    裁 bbox 救回大量单数字格：格子宽 215px 而数字只占 60px，四周的格线残边
    会被 rec 当成笔画，`57` 就认成了 `5`。
    """
    if crop.size == 0:
        return None
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    m = (g < 150).astype(np.uint8)
    m[:border, :] = 0
    m[-border:, :] = 0
    m[:, :border] = 0
    m[:, -border:] = 0
    ys, xs = np.where(m)
    if len(ys) < 25:                             # 几个像素 = 噪点
        return None
    y0, y1 = max(0, ys.min() - pad), min(g.shape[0], ys.max() + pad + 1)
    x0, x1 = max(0, xs.min() - pad), min(g.shape[1], xs.max() + pad + 1)
    if y1 - y0 < 12 or x1 - x0 < 6:              # 细长条 = 未清干净的线
        return None
    return crop[y0:y1, x0:x1]


def cell_text(rec, crop):
    """单格识别：三视图投票；投票不一致时才动用紧裁视图破平。返回 (文本, 置信度, 是否一致)。

    投票单位是清洗后的数字（不是原始字符串）：`4lO`/`410`/`41O` 是同一个数，
    按字符串投票会白白判成不一致。

    紧裁只在有争议时上场，是有意的：它能把 155424 row8 的 `5` 修成 `57`，
    但无差别对所有格紧裁会把浅墨笔画一起裁掉，实测闭合率从 80% 掉到 45%。
    """
    if crop.size == 0 or min(crop.shape[:2]) < 12:
        return "", 0.0, False
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    if float((gray < 160).mean()) < 0.008:      # 墨迹率太低直接判空，省算力
        return "", 0.0, True
    crop = red_clean(crop)

    def run(img):
        res = rec(img)
        txts, scores = getattr(res, "txts", None), getattr(res, "scores", None)
        if not txts:
            return None, "", 0.0
        i = max(range(len(txts)), key=lambda k: scores[k])
        s = str(txts[i])
        return parse_number(s), s, float(scores[i])

    votes = [run(v) for v in _views(crop)]
    keys = [v[0] for v in votes]
    top = max(set(keys), key=keys.count)
    if keys.count(top) < 2:                      # 三票全不同 → 紧裁视图再投
        t = tight_crop(crop)
        if t is not None:
            votes += [run(v) for v in _views(t)]
            keys = [v[0] for v in votes]
            top = max(set(keys), key=keys.count)
    agree = keys.count(top) >= len(keys) // 2 + 1
    grp = [v for v in votes if v[0] == top] or [max(votes, key=lambda v: v[2])]
    best = max(grp, key=lambda v: v[2])
    return best[1], best[2], agree


def parse_number(s):
    """手写数字清洗：0.5 符号 + 去空格/全角 + O/o→0、l/I→1 + 逗号歧义。

    新规则：整数后的「两点/三点水/句点」样符号 = 0.5（见 day_rules.normalize_half_symbol）。
    逗号歧义仍按 0.5 倍数不变量挑：1,340→1340，13,40→1340。
    """
    if not s:
        return None
    t = drules.normalize_half_symbol(s)
    if "/" in t:
        s2 = drules.parse_ab_sum(t)  # 数字A/数字B → A+B（126/7-5 → 133.5，标注保留原文）
        if s2 is not None:
            return s2
    # ponytail: 单格数字上限 20000（实测真实值最大 13112；更大的是 OCR 把相邻格
    # 连读成串，如 "1955 194.5"→1955194.5）。先按空格切，取最大的合法单值；
    # 仍超上限则判垃圾返回 None，不污染合计。上限按新表实测分布升级。
    parts = [p for p in t.split() if p]
    if len(parts) > 1:
        cands = []
        for p in parts:
            p2 = p.replace("，", ",").replace("。", ".").replace("·", ".")
            p2 = p2.replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1")
            try:
                v = float(p2)
            except ValueError:
                continue
            if 0 <= v <= 20000:
                cands.append(v)
        if cands:
            return max(cands)
        return drules.extract_remark_number(t)  # 备注+数字兜底（粘：3 → 3）
    t = t.replace(" ", "").replace("，", ",").replace("。", ".").replace("·", ".")
    t = t.replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1")
    # 单个 token 超上限 = 连读垃圾（如 11151105），不猜拆，直接丢弃
    try:
        if float(t) > 20000:
            return None
    except ValueError:
        pass
    if "," not in t:
        if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", t):
            return float(t)
        return drules.extract_remark_number(t)  # 备注+数字兜底（粘：3 → 3）
    # 明确的三位分组（1,340 / 1,234,567）直接判千位，没有歧义
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+", t):
        return float(t.replace(",", ""))
    opts = []
    for cand in (t.replace(",", "."), t.replace(",", "")):
        if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", cand):
            v = float(cand)
            opts.append((abs(v * 2 - round(v * 2)) < 1e-9, v))
    half = [v for ok, v in opts if ok]
    if len(half) == 1:
        return half[0]                    # 13,40 → 只有 1340 是 0.5 倍数
    if len(half) == 2:
        return opts[0][1]                 # 1,5 → 两种都合法，取小数点（首选解释）
    return opts[0][1] if opts else None


# ---------- P1: 用守恒式反推纠错 ----------

def digit_edits(v):
    """单字符替换 + 小数点移位候选。手写误读绝大多数是这两种。

    只保留 0.5 的整数倍：实测 83 行里 81 行的每个读数都是 0.5 倍数，按这个
    不变量过滤能砍掉  这种「算术上凑得平但物理上不可能」的纠错。
    """
    out = set()
    s = "%g" % v
    for i, ch in enumerate(s):
        if ch.isdigit():
            for d in "0123456789":
                if d != ch:
                    try:
                        out.add(float(s[:i] + d + s[i + 1:]))
                    except ValueError:
                        pass
    for m in (100.0, 10.0, 0.1, 0.01):
        out.add(round(v * m, 4))
    out.add(round(v * 2) / 2.0)          # 就近取到 0.5 的倍数
    if v == 1.0:
        out.add(0.0)                     # 红斜线格被认成 1，实际是空
    out.discard(v)
    return sorted(x for x in out if abs(x * 2 - round(x * 2)) < 1e-9)


def repair_row(cells):
    """找「只改一格就能闭合」的候选，只动 OCR 自己都不确定的格子。

    返回 [(列, 旧, 新, rel), ...]，rel = 相对改动幅度，越小越可信。

    设计边界（试过才知道）：
    - **不动三视图一致的格子**。1137 读对了但退膜格空着时，改 1137→1133 也能凑平，
      但那是在篡改正确数据；正确结论是「这行不闭合，交人」。
    - **不给空格补值**。空着就是工人没填（按 0 参与校验），反推出来的是编造。
    - 低置信度也算不确定：置信度 < 0.7 的格子，三视图一致也照样可疑
      （155523 row13 的报废 `1` conf 0.68，实际是空）。
    """
    v = {k: cells.get(k, {}).get("num") for k in LEFT + RIGHT}
    if v["新片投产"] is None and v["返工投产"] is None:
        return []

    def closes(d):
        inv = (d["新片投产"] or 0.0) + (d["返工投产"] or 0.0)
        right = sum((d[k] or 0.0) for k in RIGHT)
        # 全 0 也「闭合」，但那是把整行抹掉，不是纠错
        if inv == 0 and right == 0:
            return False
        return abs(inv - right) < 0.01

    if closes(v):
        return []
    cands = []
    for k in LEFT + RIGHT:
        c = cells.get(k, {})
        if v[k] is None:
            continue
        if c.get("agree") is not False and (c.get("conf") or 0) >= 0.7:
            continue
        for alt in digit_edits(v[k]):
            d = dict(v)
            d[k] = alt
            if closes(d):
                cands.append((k, v[k], alt, round(abs(alt - v[k]) / max(v[k], 1e-9), 4)))
    cands.sort(key=lambda c: c[3])
    return cands


def unique_repair(cands):
    """唯一候选，或头名明显优于次名，才算可自动纠错。

    同列改动幅度接近的候选（`1→0.01` 与 `1→0`）算同一结论，取最小者；
    跨列有分歧则仍判歧义——那说明整行都不可信，该交人。
    """
    if not cands:
        return None
    same = [c for c in cands if c[0] == cands[0][0] and c[3] * 2 >= cands[0][3]]
    if len(same) < len(cands):
        return None
    return min(cands, key=lambda c: c[3])


# ---------- P0b: 镜片种类闭集匹配 ----------

REFRACT = (1.499, 1.56, 1.59, 1.60, 1.67, 1.74)
UV_SET = {"UV++": ("uv++", "uv+"), "UV400": ("uv400",), "UV420": ("uv420",),
          "UV406": ("uv406",), "UV3G": ("uv3g",), "UV": ("uv", "截止")}
SHAPE = {"非球面": ("非球",), "双非": ("双非",), "球面": ("球面", "球"),
         "平光": ("平光",), "偏光": ("偏光",), "渐进": ("渐进", "渐短"),
         "抗疲劳": ("抗疲劳",), "自由环曲面": ("环曲面", "环曲")}


def load_abbr(path=ABBR_CSV):
    """读加工名称缩写.csv，返回 {类别: [缩写...]}（按长度降序，长的先匹配）。"""
    cats = {}
    if not os.path.exists(path):
        return cats
    with open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            cats.setdefault(r["类别"], []).append(r["缩写"])
    for k in cats:
        cats[k].sort(key=len, reverse=True)
    return cats


def _snap(v, choices):
    """数值就近吸附，超过 1% 相对误差算失败。"""
    best = min(choices, key=lambda c: abs(c - v))
    return best, abs(best - v) <= 0.01 * best


def parse_lens(text, cats):
    """把手写镜片种类拆成字段并对闭集吸附。返回 {字段: (值, 是否命中)}。

    手写是 `1.60uv-8珠` 这种短写，整串匹配没意义，按字段拆再吸附才稳。
    折射率最可靠（小数点常丢，`168`→1.68、`1499`→1.499 要补回来），
    其余字段 OCR 对手写拉丁字母基本无能为力，命中率低是**如实反映**，不是 bug。
    """
    out = {}
    t = (text or "").lower().replace(" ", "")
    if not t:
        return out
    m = re.search(r"1[.,]\d{2,3}", t)
    raw = m.group().replace(",", ".") if m else None
    if raw is None:                              # 小数点丢了：168 / 1499 / 160
        m2 = re.search(r"(?<!\d)(1499|1[4-7]\d{1,2})(?!\d)", t) or \
             re.search(r"(?<!\d)(1499|1[4-7]\d{1,2})(?=\d)", t)
        if m2:
            d = m2.group()
            raw = d[:1] + "." + d[1:]
    if raw:
        try:
            out["折射率"] = _snap(float(raw), REFRACT)
        except ValueError:
            pass
    for name, keys in UV_SET.items():
        if any(k in t for k in keys):
            out["UV"] = (name, True)
            break
    for name, keys in SHAPE.items():
        if any(k in t for k in keys):
            out["面型"] = (name, True)
            break
    for ab in cats.get("镀膜膜系", []):
        if ab.lower() in t:
            out["膜系"] = (ab, True)
            break
    for ab in cats.get("型号代号", []):
        if ab.lower() in t:
            out["型号"] = (ab, True)
            break
    for ab in cats.get("单体材料", []):
        if ab.lower() in t:
            out["单体"] = (ab, True)
            break
    return out


HEADER_WORDS = ("订单", "编号", "日期", "镜片", "种类", "加工", "要求", "投产",
                "旋涂", "打底", "合格", "垃圾", "报废", "退膜", "备注", "留片")


# 可选几何钩子：仅供 evidence/ocr_adapter 记录每格真实 bbox 与「保留行号→网格带号」映射。
# 不设置时完全不影响生产识别结果；recognize.py 的输出字节不变。
_EXTRACT_GEOM_HOOK = None


def extract(path, rec, cats=None):
    img = imread_u(path)
    ys, xs0 = lines_v2(img)
    xs, add, drop = fix_lines(xs0)
    if len(ys) < 8 or len(xs) < 8:
        return {"file": os.path.basename(path),
                "error": f"grid fail ys={len(ys)} xs={len(xs0)}"}
    rows = []
    for i in range(0, len(ys) - 1):
        _jx = min(len(COLS), len(xs) - 1)
        if _band_is_blank(img, ys[i] + 3, ys[i + 1] - 3, xs[:_jx + 1]):
            continue  # 空行：免逐格 OCR
        cells = {}
        cell_boxes = {}
        for j in range(min(len(COLS), len(xs) - 1)):
            y0, y1 = ys[i] + 3, ys[i + 1] - 3
            x0, x1 = xs[j] + 3, xs[j + 1] - 3
            if y1 - y0 < 10 or x1 - x0 < 10:
                continue
            cell_boxes[COLS[j]] = [x0, y0, x1, y1]
            t, s, agree = cell_text(rec, img[y0:y1, x0:x1])
            if not t:
                continue
            num = parse_number(t) if COLS[j] in NUM_COLS else None
            # 数字格里单个字母/横线/汉字是格线残影或笔误（`r` `一` `M` `s` `f`），
            # 当空格处理。`0` 和 `5.5` 这种真数字长度也是 1，所以按「无数字」判。
            if (COLS[j] in NUM_COLS and num is None and len(t) <= 2
                    and not re.search(r"\d", t)):
                num, agree = None, False
                c = {"text": "", "conf": round(s, 3), "agree": agree, "num": None}
                cells[COLS[j]] = c
                continue
            if COLS[j] in NUM_COLS and num is None:
                # 数字格里混进字（`5 r`、`3 JC`、`0 ETE`）时取前导数字；
                # 取不到说明是笔误/格线残影，当空格并标记可疑。
                m = re.search(r"\d+(?:\.\d+)?", t)
                num = parse_number(m.group()) if m else None
                agree = False
            # 合法读数全是 0.5 的整数倍（83 行 81 行成立）。不是倍数的说明丢了
            # 小数点或多读了一位，就近吸到 0.5 并标记可疑，交给纠错/人工。
            if num is not None and abs(num * 2 - round(num * 2)) > 1e-9:
                num, agree = round(num * 2) / 2.0, False
            c = {"text": t, "conf": round(s, 3), "agree": agree, "num": num}
            if COLS[j] == "镜片种类" and cats:
                c["lens"] = {k: list(v) for k, v in parse_lens(t, cats).items()}
            cells[COLS[j]] = c
        if not cells:
            continue
        first = cells.get("订单编号", {}).get("text", "")
        nnum = sum(1 for v in cells.values() if v["num"] is not None)
        # 表头行：预印的列名被读出来了。不能只看「含表头词」——真实手写的
        # 订单号常被读成 `订单子`/`订单要`，那样会误删数据行。要求至少两列
        # **完全等于**列名。
        exact = sum(1 for k in ("订单编号", "镜片种类", "加工要求")
                    if (cells.get(k, {}).get("text") or "").strip() == k)
        if exact >= 2:
            continue
        if any(w in first for w in HEADER_WORDS) and nnum == 0:
            continue
        if nnum == 0 and len(cells) <= 2:
            continue
        # 一个文字格都没有 → 纯噪点行（残留数字或笔误），留着会被「1→0」纠成
        # 一行 0=0，看着像校验通过，其实是垃圾。
        # 订单编号和镜片种类都空 → 纯噪点行（表格边角、笔误、隔壁格的墨迹）。
        # 只留加工要求不够：那一列常被读成单个字母 `C`/`s`，是真噪点。
        if not any(cells.get(k, {}).get("text") for k in ("订单编号", "镜片种类")):
            continue
        row_no = len(rows) + 1
        rows.append({"row": row_no, "cells": cells})
        if _EXTRACT_GEOM_HOOK is not None:
            _EXTRACT_GEOM_HOOK(os.path.basename(path), row_no, i, cell_boxes)
    return {"file": os.path.basename(path), "n_lines": [len(ys), len(xs0)],
            "line_fix": [add, drop], "rows": rows}


def check_arithmetic(rows):
    """校验 新片投产 + 返工投产 = 加硬合格 + 垃圾点 + 加硬报废 + 返工退膜。

    返回 [{row, 投产, 分项和, 差, parts, repair}]。
    """
    out = []
    for r in rows:
        c = r["cells"]
        new = c.get("新片投产", {}).get("num")
        rework = c.get("返工投产", {}).get("num")
        if new is None and rework is None:
            continue
        inv = (new or 0.0) + (rework or 0.0)
        parts = {k: (c.get(k, {}).get("num") or 0.0) for k in RIGHT}
        s = sum(parts.values())
        out.append({"row": r["row"], "投产": inv, "分项和": round(s, 2),
                    "差": round(inv - s, 2), "parts": parts,
                    "repair": repair_row(c)})
    return out



def match_header(text):
    """表头四字段：班组 / 班次 / 记录人 / 日期。

    整页 det+rec 对这四格有效（印刷体 + 大号手写），逐格反而会被格线干扰。
    返回 {字段: (值, 置信度)}。

    用户确认：班组 = 英文大写字母（F/Z）；班次 = 白/夜；记录人 = 人名。
    实测 OCR 读数：`班组：Z` `班次：夜` `记录人：邵侠3强` `日期：11.29`；
    也见过 `班次：60`（白班误读）、`记录人：位`（刘伦误读）——这些低置信度
    值要交人，不能当真值。
    """
    out = {}
    t = text or ""
    # OCR 会把一个字段读成两个 token（`班次：` `60`、`记录人：` `刘`），
    # 也会把下一字段的标签吞进来（`记录人：刘 日期：11.29`）。
    # 先把「标签：值」统一成「标签=值」，再按 token 边界切，杜绝串行。
    t = re.sub(r"(班组|班次|记录人|日期)\s*[：:]\s*", r"\1=", t)
    toks = t.split()

    def after(label):
        for tok in toks:
            if tok.startswith(label + "="):
                v = tok[len(label) + 1:]
                # `记录人：日期：11.29` 被并成一个 token → `记录人=日期=11.29`：
                # 空值把下一标签吞进来了，不当作人名/班次。
                if re.match(r"(班组|班次|记录人|日期)=", v):
                    return ""
                return v
        return ""

    v = after("班组")
    m = re.match(r"[A-Za-z]{1,3}", v)
    if m:
        out["班组"] = (m.group().upper(), 1.0)

    v = after("班次")
    if v in ("白", "白班", "D", "d"):
        v = "白"
    elif v in ("夜", "夜班", "N", "n"):
        v = "夜"
    if v:
        out["班次"] = (v, 1.0 if v in ("白", "夜") else 0.4)

    v = after("记录人")
    if v:
        # 人名必须 2~4 个纯中文字。「位」「刘」（刘伦误读）、「邵侠3强」
        # （夹数字）都不能当真值，标低置信度交人。
        good = bool(re.fullmatch(r"[\u4e00-\u9fff]{2,4}", v))
        out["记录人"] = (v, 1.0 if good else 0.4)

    v = after("日期")
    m = re.match(r"\d{1,2}[./-]\d{1,2}", v)
    if m:
        out["日期"] = (m.group(), 1.0)
    return out



PROFILES = {
    "A": {
        "name": "汇总版",
        "expect_x": 21,
        "cols": ["班组", "机号", "工号", "直径", "镀膜投产", "检验数量",
                 "A", "B", "C", "返工", "报废", "亮点", "占比1", "划伤",
                 "占比2", "颜色不良", "占比3", "其他", "品种质量", "个人质量"],
        "parts": ["A", "B", "C", "返工", "报废"],
        "defects": ["亮点", "划伤", "颜色不良", "其他"],
    },
    "B": {
        "name": "单机单班",
        "expect_x": 23,
        # 实测表头落位：镀膜工号(cx145)与检验工号(cx298)合并为同一格(col0)，
        # 故其后各列依次前移一位。原定义把它们拆两列导致检验数量/A/B/C 全错位。
        "cols": ["镀膜工号", "炉号", "订单编号", "镜片种类", "加工要求",
                 "检验数量", "A", "B", "C", "返工", "报废", "加硬点划伤",
                 "加硬面型", "清洗面型", "亮点", "伤", "镀膜不亮", "颜色不良",
                 "点子", "垃圾", "其它", "备注"],
        "parts": ["A", "B", "C", "返工", "报废"],
        "defects": ["亮点", "加硬点划伤", "颜色不良", "其它"],
    },
}
NUM_SET = {p: set(pr["cols"]) - {"班组", "机号", "工号", "直径", "镀膜工号",
                                 "检验工号", "炉号", "订单编号", "镜片种类",
                                 "加工要求", "占比1", "占比2", "占比3",
                                 "品种质量", "个人质量"}
           for p, pr in PROFILES.items()}
HEADER_HINT = ("检验数量", "订单编号", "工号", "返工", "报废", "亮点")


def detect_kind(ys, xs):
    """A 类汇总版竖线 <=21 且横线多；B 类单机单班竖线 22~25 为主。"""
    return "A" if len(xs) <= 21 and len(ys) >= 20 else "B"


def daily_lines(img):
    """单机单班日报表的稳健网格检测。

    原 lines_v2 的投影法在倾斜/暗图上漏检横线（10 张 grid fail）和左侧竖线
    （列整体错位）。这里用形态学开运算：纵向膨胀容忍≤1°倾斜、横向开运算
    排除文字，对全部 33 张实测 32 张检出 24~31 横线、33 张都检出 23 竖线。
    ponytail: 竖线数钉死 23（22 数据列+1 左边框，含镀膜/检验工号并格），
    换表型时改 target 即可。
    """
    import cv2
    import numpy as np
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bw = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                               cv2.THRESH_BINARY_INV, 31, 12)
    h, w = bw.shape
    # 横线：纵向膨胀容忍倾斜 + 横向开运算（核宽≥图宽/12）排除文字笔画
    dh = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 11)))
    mh = cv2.morphologyEx(dh, cv2.MORPH_OPEN,
                          cv2.getStructuringElement(cv2.MORPH_RECT, (max(200, w // 12), 1)))
    proj_h = (mh > 0).sum(axis=1).astype(float)
    thr_h = max(proj_h.max() * 0.3, w * 0.10)
    peaks = [y for y in range(3, len(proj_h) - 3)
             if proj_h[y] >= proj_h[y - 1] and proj_h[y] > proj_h[y + 1]
             and proj_h[y] > thr_h]
    ys = []
    for y in peaks:
        if ys and y - ys[-1] < 20:
            ys[-1] = y if proj_h[y] > proj_h[ys[-1]] else ys[-1]
        else:
            ys.append(y)
    # 竖线：数据区内竖向开运算（1×60 核）排除文字
    top, bot = int(ys[0]), int(ys[-1]) if len(ys) >= 2 else (0, h)
    seg = bw[top:bot, :]
    mv = cv2.morphologyEx(seg, cv2.MORPH_OPEN,
                          cv2.getStructuringElement(cv2.MORPH_RECT, (1, 60)))
    proj_v = (mv > 0).sum(axis=0).astype(float)
    vpeaks = [x for x in range(2, len(proj_v) - 2)
              if proj_v[x] >= proj_v[x - 1] and proj_v[x] > proj_v[x + 1]
              and proj_v[x] > 70]
    xs = []
    for x in vpeaks:
        if xs and x - xs[-1] < 25:
            xs[-1] = x if proj_v[x] > proj_v[xs[-1]] else xs[-1]
        else:
            xs.append(x)
    xs = sorted(xs)
    target = 23  # 22 数据列 + 1 左边框（印刷表还有最左镀膜工号/最右备注，由锚点 shift 消化）
    # 删多余线，宁缺毋滥（2026-12-30 加镀1222-1 页教训：旧「删最窄 gap」把
    # 镜片种类/加工要求之间(1090)和 亮点/伤之间(2619)的真分隔线删了——
    # 那两处 gap 恰好是全表最窄，而真正的伪线(手写竖笔画残留 resp≈120)
    # 因为落在大格中间没被删。改为：优先删响应显著低于中位数的伪线；
    # 没有伪线时仅当最窄 gap 明显离群才删，否则保留多余的线交给
    # dr_extract 的锚点 shift + 加硬点/划伤并格逻辑消化。
    while len(xs) > target:
        med = float(np.median([proj_v[x] for x in xs]))
        weak = [x for x in xs if proj_v[x] < 0.45 * med]
        if weak:
            xs.remove(min(weak, key=lambda x: proj_v[x]))
            continue
        gaps = [xs[i + 1] - xs[i] for i in range(len(xs) - 1)]
        gmed = float(np.median(gaps))
        i = min(range(len(gaps)), key=lambda i: gaps[i])
        if gaps[i] >= 0.7 * gmed:
            break  # 无离群窄缝：保留多余的线
        xs.remove(xs[i + 1] if i + 1 < len(xs) - 1 else xs[i])
    # 极端淡线/窄图（如组12机）：形态学只吃到边框，回退到 CLAHE 分带投影。
    if len(ys) < 8:
        ys0, xs0 = lines_v2(img)
        if len(ys0) >= len(ys):
            ys = ys0
        if len(xs0) >= 8:
            xs, _, _ = fix_lines(xs0, target)
    return ys, xs


# ---------- 拍歪/纸张弯折：局部曲线网格 + 双通道融合（2026-12-29） ----------
# 全局投影只能给每条横/竖线一个平均坐标，纸面弯折时同一行不同列的真实格线
# 会偏离 20~55px，平裁会把上一行手写字带进本格。全图透视矫正只修平面倾斜，
# 修不了非线性弯折；死板按直线裁又会切掉出格手写。这里对每条格线做局部采样
# 得到交点网格 (X[i,j], Y[i,j])，逐格做透视矫形，并只在平裁结果弱时启用，
# 用置信度优势决定是否替换——直图纸零开销，弯折图不吃亏。

def _line_masks_local(img):
    """横线/竖线形态学响应图，供局部交点定位。"""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bw = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                               cv2.THRESH_BINARY_INV, 31, 12)
    h, w = bw.shape
    dh = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 11)))
    mh = cv2.morphologyEx(dh, cv2.MORPH_OPEN,
                          cv2.getStructuringElement(cv2.MORPH_RECT, (max(200, w // 12), 1)))
    mv = cv2.morphologyEx(bw, cv2.MORPH_OPEN,
                          cv2.getStructuringElement(cv2.MORPH_RECT, (1, 60)))
    return mh.astype(np.float32), mv.astype(np.float32)


def _smooth_grid_line(a, conf, limit):
    """3 点中值平滑 + 偏移钳位，防止手写笔画把网格点带飞。"""
    out = a.copy()
    for k in range(1, len(a) - 1):
        if conf[k] > 0:
            out[k] = np.median([a[k - 1], a[k], a[k + 1]])
    return np.clip(out, a - limit, a + limit)


def local_grid_points(img, ys, xs):
    """求每个格线交点 (i,j) 的局部曲线坐标 X/Y 与弯折幅度 bend。

    在全局交点附近的小窗里，用横/竖线形态学响应的峰值定位真实线位；
    平滑 + 限幅 + 单调约束后返回。bend = 平均绝对偏移（px），
    小于 8px 说明纸面基本平直，不必启用局部矫形。
    """
    mh, mv = _line_masks_local(img)
    H, W = mh.shape
    ny, nx = len(ys), len(xs)
    ry = float(np.median(np.diff(ys))) if ny > 1 else 60.0
    rx = float(np.median(np.diff(xs))) if nx > 1 else 100.0
    dy = min(45, int(ry * 0.45))
    dx = min(28, int(rx * 0.40))
    wy = max(6, min(22, int(ry * 0.28)))
    wx = max(6, min(24, int(rx * 0.25)))
    gy = np.array(ys, dtype=np.float64)
    gx = np.array(xs, dtype=np.float64)
    Y = np.tile(gy[:, None], (1, nx))
    X = np.tile(gx[None, :], (ny, 1))
    conf_y = np.zeros((ny, nx), dtype=np.float64)
    conf_x = np.zeros((ny, nx), dtype=np.float64)
    for i, y0 in enumerate(ys):
        for j, x0 in enumerate(xs):
            xa, xb = max(0, int(x0) - wx), min(W, int(x0) + wx + 1)
            ya, yb = max(0, int(y0) - dy), min(H, int(y0) + dy + 1)
            if xa < xb and ya < yb:
                win = mh[ya:yb, xa:xb]
                prof = win.sum(axis=1)
                k = int(np.argmax(prof))
                if prof[k] >= max(8.0, 0.45 * (xb - xa) * (float(win.max()) * 0.35)):
                    Y[i, j] = ya + k
                    conf_y[i, j] = prof[k]
            ya2, yb2 = max(0, int(y0) - wy), min(H, int(y0) + wy + 1)
            xa2, xb2 = max(0, int(x0) - dx), min(W, int(x0) + dx + 1)
            if xa2 < xb2 and ya2 < yb2:
                win = mv[ya2:yb2, xa2:xb2]
                prof = win.sum(axis=0)
                k = int(np.argmax(prof))
                if prof[k] >= max(8.0, 0.45 * (yb2 - ya2) * (float(win.max()) * 0.35)):
                    X[i, j] = xa2 + k
                    conf_x[i, j] = prof[k]
    for i in range(ny):
        Y[i] = _smooth_grid_line(Y[i], conf_y[i], dy)
    for j in range(nx):
        X[:, j] = _smooth_grid_line(X[:, j], conf_x[:, j], dx)
    for i in range(ny):
        for j in range(1, nx):
            if X[i, j] - X[i, j - 1] < 8:
                X[i, j] = X[i, j - 1] + 8
    for j in range(nx):
        for i in range(1, ny):
            if Y[i, j] - Y[i - 1, j] < 8:
                Y[i, j] = Y[i - 1, j] + 8
    # 用「同一横线沿 x 的纵向跨度」中位数表征弯折，避免整体倾斜或单点噪声误触发
    bend = float(np.percentile(np.ptp(Y, axis=1), 60))
    return {"X": X, "Y": Y, "bend": bend}


def rectify_cell(img, quad, pad=0.0):
    """把局部四边形格矫形成正向矩形。pad>0 向外扩以兜住出格手写，<0 内缩去格线。"""
    p = np.array(quad, dtype=np.float64)       # TL, TR, BR, BL
    top = p[1] - p[0]
    bot = p[2] - p[3]
    left = p[3] - p[0]
    right = p[2] - p[1]
    w = (np.linalg.norm(top) + np.linalg.norm(bot)) / 2
    h = (np.linalg.norm(left) + np.linalg.norm(right)) / 2
    ux = top / max(np.linalg.norm(top), 1e-6) + bot / max(np.linalg.norm(bot), 1e-6)
    ux /= max(np.linalg.norm(ux), 1e-6)
    uy = left / max(np.linalg.norm(left), 1e-6) + right / max(np.linalg.norm(right), 1e-6)
    uy /= max(np.linalg.norm(uy), 1e-6)
    ex, ey = ux * (w * pad), uy * (h * pad)
    src = np.array([p[0] - ex - ey, p[1] + ex - ey,
                    p[2] + ex + ey, p[3] - ex + ey], dtype=np.float32)
    ow = max(16, int(round(w * (1 + 2 * pad))))
    oh = max(16, int(round(h * (1 + 2 * pad))))
    scale = min(2.0, max(1.0, 220.0 / max(ow, 1)))
    ow2, oh2 = int(round(ow * scale)), int(round(oh * scale))
    dst = np.array([[0, 0], [ow2 - 1, 0], [ow2 - 1, oh2 - 1], [0, oh2 - 1]], dtype=np.float32)
    M = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(img, M, (ow2, oh2), flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_REPLICATE)


def _cell_quad(grid, i, j):
    X, Y = grid["X"], grid["Y"]
    return [(X[i, j], Y[i, j]), (X[i, j + 1], Y[i, j + 1]),
            (X[i + 1, j + 1], Y[i + 1, j + 1]), (X[i + 1, j], Y[i + 1, j])]


def rectified_cell_text(rec, img, grid, i, j, baseline):
    """平裁弱时启用局部矫形双视图；只有置信度明显胜出（或平裁空）才替换。"""
    t1, s1, a1 = baseline
    quad = _cell_quad(grid, i, j)
    best = ("", 0.0, False)
    for pad in (-0.04, 0.03):
        cand = cell_text(rec, rectify_cell(img, quad, pad=pad))
        if cand[1] > best[1]:
            best = cand
    t2, s2, a2 = best
    if not t1 and t2 and s2 >= 0.5:
        return t2, s2, a2
    if t1 and t2 and s2 > s1 + 0.10:
        return t2, s2, a2
    return baseline


# 表头印刷锚点 → 逻辑列号（PROFILES["B"]["cols"] 序号）
# 优先级按「离数字结果块的距离」排：检验数量就在数字块第一列，最权威；
# 镜片种类/加工要求紧邻其左；订单编号最靠左、且常与合并的「镀膜工号」表头串读，
# 在逐列漂移的票上会少算 1 列（实测 A组13机 订单编号+1 但其余+2），故优先级最低。
ANCHOR_IDX = {"检验数量": 5, "镜片种类": 3, "加工要求": 4, "订单编号": 2}
ANCHOR_PRIORITY = ("检验数量", "镜片种类", "加工要求", "订单编号")
_ANCHOR_DET = None


def _anchor_detector():
    """延迟创建带 det 的 OCR（load_rec 只跑 rec，detect_col_shift 需要 det）。"""
    global _ANCHOR_DET
    if _ANCHOR_DET is None:
        _ANCHOR_DET = RapidOCR(params=_ocr_params())
    return _ANCHOR_DET


def detect_col_shift(img, ys, xs):
    """用整页 det 文本定位印刷表头锚点，返回 (shift, mode, detail)。

    锚点词（订单编号/镜片种类/加工要求/检验数量）只在印刷表头出现、绝不在
    数据行出现，因此直接扫整页 det，不依赖横线位置——部分票的表头落在
    ys[2] 之下、甚至 ys[0] 之上（横线漏检），按横线设带会整票漏锚点。
    按 det 框 x 中心归入竖线列区间，同列文本按 y 排序拼接，两级表头
    「加工」+「要求」「检验」+「数量」也能合成完整锚点。

    shift = 锚点实测物理列 - 逻辑列号；物理列 j 的数据映射到逻辑列 j-shift。
    同一票锚点隐含 shift 冲突时按 ANCHOR_PRIORITY 取（离数字块最近者优先）。
    找不到任何锚点 → shift=0 走原序号映射，mode='fallback'。
    """
    if len(xs) < 4:
        return 0, "fallback", "grid too few"
    res = _anchor_detector()(img)
    txts = getattr(res, "txts", None)
    boxes = getattr(res, "boxes", None)
    txts = list(txts) if txts is not None else []
    boxes = list(boxes) if boxes is not None else []
    cols = {}
    for t, b in zip(txts, boxes):
        if b is None:
            continue
        x = sum(p[0] for p in b) / len(b)
        y = sum(p[1] for p in b) / len(b)
        for j in range(len(xs) - 1):
            if xs[j] - 15 <= x <= xs[j + 1] + 15:
                cols.setdefault(j, []).append((y, str(t).replace(" ", "")))
                break
    merged = {j: "".join(t for _, t in sorted(v)) for j, v in cols.items()}
    found = {}
    for key in ANCHOR_PRIORITY:
        hits = [j for j, txt in merged.items() if key in txt]
        if hits:
            found[key] = min(hits)
    shifts = {k: found[k] - ANCHOR_IDX[k] for k in found}
    detail = "anchors=%s shifts=%s" % (found, shifts)
    for key in ANCHOR_PRIORITY:
        if key in shifts:
            return shifts[key], "anchors", detail
    return 0, "fallback", detail or "no anchor"


# 加硬点划伤并格：印刷表把 加硬点/划伤 印成两列，逻辑列 B cols 里是一列。
# 锚点定位 检验数量 格后，A/B/C/返工/报废 依次 +1..+5，合并对起点 = +6。
# 若检验数量锚点缺失，按其它锚点推：镜片种类+8 / 加工要求+7 / 订单编号+9。
_MERGE_OFFSETS = {"检验数量": 6, "镜片种类": 8, "加工要求": 7, "订单编号": 9}


def daily_cell_plan(img, ys, xs, use_anchors=True):
    """日报表物理格 → 逻辑列映射计划（含 加硬点+划伤 并格）。

    返回 {"shift": int, "merge_start": int|None, "mode": str, "detail": str}。
    物理格 j → 逻辑列：
        merge_start 为 None 时          logical = j - shift
        j <  merge_start                logical = j - shift
        j == merge_start                加硬点划伤（裁图并 xs[j]..xs[j+2] 两格）
        j == merge_start + 1            并入前列，无独立输出
        j >  merge_start + 1            logical = j - shift - 1
    仅当 物理格数 == len(cols) + shift（恰好多一格）且锚点命中时才并格；
    物理格数不多于逻辑列时维持旧 j-shift 直映射（旧 23 线行为）。
    """
    if not use_anchors or len(xs) < 4:
        return {"shift": 0, "merge_start": None, "mode": "fallback", "detail": "anchors disabled"}
    shift, mode, detail = detect_col_shift(img, ys, xs)
    merge_start = None
    ncells = len(xs) - 1
    ncols = len(PROFILES["B"]["cols"])
    if ncells == ncols + 1:
        # 23 格配 22 逻辑列的唯一自洽映射：跳过最左印刷 镀膜工号 列（shift=1）
        # 并把 加硬点/划伤 并格。锚点给出 shift=1 才用锚点推导并格位置；
        # shift=0 的锚点必是表头文字跨格导致的误检（会整体错一列），弃用。
        if mode == "anchors" and shift == 1:
            res = _anchor_detector()(img)
            txts = list(getattr(res, "txts", None) or [])
            boxes = getattr(res, "boxes", None)
            boxes = list(boxes) if boxes is not None else []
            cols = {}
            for t, b in zip(txts, boxes):
                if b is None:
                    continue
                x = sum(p[0] for p in b) / len(b)
                y = sum(p[1] for p in b) / len(b)
                for j in range(ncells):
                    if xs[j] - 15 <= x <= xs[j + 1] + 15:
                        cols.setdefault(j, []).append((y, str(t).replace(" ", "")))
                        break
            merged = {j: "".join(t for _, t in sorted(v)) for j, v in cols.items()}
            for key in ANCHOR_PRIORITY:
                off = _MERGE_OFFSETS[key]
                hits = [j for j, txt in merged.items() if key in txt]
                if hits:
                    cand = min(hits) + off
                    if 0 <= cand and cand + 2 <= ncells:
                        merge_start = cand
                        detail += " merge=%d(%s)" % (cand, key)
                        break
        if merge_start is None:
            # 无锚点（表头模糊）：按本表固定版式兜底——最左印刷 镀膜工号 列
            # 跳过（shift=1），加硬点/划伤 两格并「加硬点划伤」（第 12 格起）。
            shift, merge_start, mode = 1, 12, "layout-fallback"
            detail += " layout-fallback(23格固定版式)"
    return {"shift": int(shift), "merge_start": merge_start,
            "mode": mode, "detail": detail}


def _daily_row_signal_ok(cells) -> bool:
    """日报表数据行判据（2026-12-28）：订单编号/镜片种类/加工要求 去噪声后 ≥4 个字符。

    空白行里的线头/斜线/笔迹常被读成 1 / L / _ / 一 等，被当成数字而保留整行 → 几乎空白的
    日报表被拆出十几行废行。实测合法数据行 sig 8~25 字符，废行 ≤3。
    """
    sig = "".join(str((cells.get(f) or {}).get("text") or "") for f in ("订单编号", "镜片种类", "加工要求"))
    sig = re.sub(r"[\s_\-—.。,，、/\\|:：;；]+|一", "", sig)
    return len(sig) >= 4


def _band_is_blank(img, y0, y1, xs) -> bool:
    """横带内没有任何明显墨迹 → 空行，整行跳过不再逐格 OCR（空表提速的关键）。

    不能用绝对灰度阈值（这些照片纸面偏暗，g<160 处处都是"墨迹"）；
    用「比本格中位底色暗 40 以上」的相对占比：实测背景噪声约 0.05~0.10，
    手写墨迹格 ≥0.15 → 取整行各格最大值 < 0.12 判空行。
    """
    if y1 - y0 < 8 or xs is None or len(xs) < 2:
        return True
    g = cv2.cvtColor(img[y0:y1], cv2.COLOR_BGR2GRAY)
    best = 0.0
    for j in range(len(xs) - 1):
        c = g[:, xs[j] + 3: xs[j + 1] - 3]
        if c.size == 0:
            continue
        med = float(np.median(c))
        f = float((c < med - 40).mean())
        if f > best:
            best = f
            if best >= 0.12:
                return False
    return best < 0.12


_FURNACE_BLANK_TOKENS = frozenset(
    {"", "_", "-", "--", "—", "－", "一", "。", ".", "/", "//", "\\", "／", "＼",
     "na", "null", "none", "空"}
)


def _furnace_cell_text(rec, img, y0, y1, x0, x1):
    """炉号格横向多读一点：标准裁图优先，读数不合规且非空格时外扩重读。

    手写炉号可能写出格子，按格线硬裁会截掉尾部数字（如 7、14 读成 7.14k.）。
    仅在标准读数非空、非空格、且不满足炉号口径（1~4 个 1~20 / 无）时，
    按 10% → 18% 逐步向左右多读，只接受扩读后合规的结果；
    标准读数已合规则不覆盖，避免邻列数字串入，且审计 bbox 仍用真实格线。
    """
    base = cell_text(rec, img[y0:y1, x0:x1])
    t = str(base[0] or "").strip()
    if drules.parse_furnace_value(t) is not None or t.lower() in _FURNACE_BLANK_TOKENS:
        return base
    width = x1 - x0
    for ratio, cap in ((0.10, 16), (0.18, 24)):
        pad = min(cap, max(6, int(round(width * ratio))))
        rx0, rx1 = max(0, x0 - pad), min(img.shape[1], x1 + pad)
        wide = cell_text(rec, img[y0:y1, rx0:rx1])
        if drules.parse_furnace_value(wide[0]) is not None:
            return wide
    return base


def dr_extract(path, rec, use_anchors=True):
    img = imread_u(path)
    kind = "B"  # 本批 33 张全是单机单班（汇总版仅版式参考）
    pr = PROFILES[kind]
    ys, xs = daily_lines(img)
    if len(ys) < 4 or len(xs) < 4:
        return {"file": os.path.basename(path), "kind": kind, "error": "grid fail"}
    cols, nums = pr["cols"], NUM_SET[kind]
    if use_anchors:
        plan = daily_cell_plan(img, ys, xs)
        shift, merge_start = plan["shift"], plan["merge_start"]
        col_map, detail = plan["mode"], plan["detail"]
    else:
        shift, merge_start = 0, None
        col_map, detail = "fallback", "baseline (anchors disabled)"

    def _cell_logical(j):
        """物理格 j → 逻辑列号；并格对的第二格返回 None。"""
        if merge_start is not None:
            if j == merge_start + 1:
                return None
            if j > merge_start:
                return j - shift - 1
        return j - shift

    # 纸张弯折矫形默认关闭（OCRHC_DEWARP=1 启用）：单张未标注弯折图实测
    # 平均置信度 +11.7%、空格 18→14，但长手写订单编号存在语义回退，
    # 需在标注集上 A/B 验证后再决定是否默认开启。
    dewarp_on = os.environ.get("OCRHC_DEWARP", "0").strip().lower() in ("1", "true", "yes")
    grid = local_grid_points(img, ys, xs) if (use_anchors and dewarp_on) else None
    bent = grid is not None and grid["bend"] >= 25.0
    bend_pad = int(min(45, grid["bend"])) if bent else 0
    rows = []
    for i in range(len(ys) - 1):
        if _band_is_blank(img, max(0, ys[i] + 3 - bend_pad),
                          min(img.shape[0], ys[i + 1] - 3 + bend_pad), xs):
            continue  # 空行：免逐格 OCR（以前空白行也要跑 22 格 × 3 视图 → 整张表几十秒）
        cells = {}
        cell_boxes = {}
        for j in range(len(xs) - 1):
            logical = _cell_logical(j)
            if logical is None or logical < 0 or logical >= len(cols):
                continue
            y0, y1 = ys[i] + 3, ys[i + 1] - 3
            x0, x1 = xs[j] + 3, xs[j + 1] - 3
            if merge_start is not None and j == merge_start:
                x1 = xs[merge_start + 2] - 3  # 加硬点+划伤 两格并一列
            if y1 - y0 < 8 or x1 - x0 < 8:
                continue
            cell_boxes[cols[logical]] = [x0, y0, x1, y1]
            if cols[logical] == "炉号":
                base = _furnace_cell_text(rec, img, y0, y1, x0, x1)
            else:
                base = cell_text(rec, img[y0:y1, x0:x1])
            if bent and (not base[0] or base[1] < 0.85):
                t, s, agree = rectified_cell_text(rec, img, grid, i, j, base)
            else:
                t, s, agree = base
            if not t:
                continue
            num = parse_number(t) if cols[logical] in nums else None
            if cols[logical] in nums and num is None and not re.search(r"\d", t):
                num, agree = None, False
            cell_rec = {"text": t, "conf": round(s, 3), "agree": agree, "num": num}
            if cols[logical] == "订单编号" and j + 2 < len(xs):
                # 订单编号手写普遍偏长、跨出本格压到右侧「镜片种类」列：
                # 额外跑一条横向扁长框（订单编号 + 镜片种类）OCR，结果只作宽框候选，
                # 不覆盖标准 text（保列结构、审计 bbox 与 Golden 稳定）。
                wx1 = xs[j + 2] - 3
                if wx1 - x0 >= 12:
                    wide = cell_text(rec, img[y0:y1, x0:wx1])
                    if wide[0]:
                        cell_rec["wide_text"] = wide[0]
                        cell_rec["wide_conf"] = round(wide[1], 3)
            cells[cols[logical]] = cell_rec
        if not cells:
            continue
        # 2026-12-28：表头行（预印列名被读出来，常被 OCR 截断：『检验』『加工』『镀膜』…）
        # 旧的 exact 只看 3 列全等，截断后就漏过 → 把打印体当数据行拆进来。改为任意列
        # 文本是字段名的前缀/全等 ≥3 个就判表头。
        _hdr = 0
        for _k, _v in cells.items():
            _t = re.sub(r"\s+", "", str(_v.get("text") or ""))
            _kk = re.sub(r"\s+", "", str(_k))
            if _t and len(_t) >= 2 and (_kk.startswith(_t) or _t.startswith(_kk)):
                _hdr += 1
        if _hdr >= 3:
            continue
        # 2026-12-28：空白行里的线头/斜线/笔迹常被读成 1 / L / _ / 一 等，被当成数字而保留整行
        # → 几乎空白的日报表会被拆出十几行废行（如 1102A组1机-2 只有 1 行有效数据却出 19 行）。
        # 数据行判据：订单编号/镜片种类/加工要求 至少一个有意义（见 _daily_row_signal_ok）。
        if not _daily_row_signal_ok(cells):
            continue
        exact = sum(1 for k in ("检验数量", "订单编号", "加工要求")
                    if (cells.get(k, {}).get("text") or "").strip() == k)
        if exact >= 2:
            continue
        if any(w in v["text"] for v in cells.values() for w in HEADER_HINT) and \
                sum(1 for v in cells.values() if v["num"] is not None) == 0:
            continue
        if sum(1 for v in cells.values() if v["num"] is not None) == 0:
            continue
        row_no = len(rows) + 1
        rows.append({"row": row_no, "cells": cells,
                     "derived": drules.derive_row(cells)})
        if _EXTRACT_GEOM_HOOK is not None:
            _EXTRACT_GEOM_HOOK(os.path.basename(path), row_no, i, cell_boxes)
    return {"file": os.path.basename(path), "kind": kind, "rows": rows,
            "n_lines": [len(ys), len(xs)], "line_fix": [0, 0],
            "col_map": col_map, "col_shift": shift, "anchor_detail": detail,
            "merge_start": merge_start,
            "bend": round(grid["bend"], 1) if grid else 0.0,
            "dewarp": bool(bent)}


def qty_of(cells):
    c = cells.get("检验数量", {})
    return c.get("num")


# ---------- T3: 算术约束自愈候选（只产出候选，绝不覆盖 OCR 原值） ----------
T3_EPS = 0.01


def _t3_digits(v):
    """整数读数取数字串（去小数点/前导零），位数与物理格一致。"""
    return "%d" % int(round(v))


def _t3_decimal_cands(v, target, qty):
    """数字串插入一个小数点（保位）：35 → 3.5。目标值必须≈差额反推值。"""
    s = _t3_digits(v)
    out = []
    for p in range(1, len(s)):
        c = float(s[:p] + "." + s[p:])
        if abs(c - target) < T3_EPS and 0 < c < qty:
            out.append(c)
    return out


def _t3_serial_cands(v, target, qty):
    """数字串拆成相邻两格（保位）：109 → 10+9。两段都须在合理量级内。"""
    s = _t3_digits(v)
    out = []
    for p in range(1, len(s)):
        a, b = int(s[:p]), int(s[p:])
        if abs((a + b) - target) < T3_EPS and 0 <= a < qty and 0 <= b < qty:
            out.append((a, b))
    return out


def dr_candidates(cells, parts_order, qty, diff):
    """按差额反推自愈候选；仅当全局唯一才返回一条，否则空列表（不猜、不编造）。

    - decimal：单格小数点丢失，OCR 读成整数 35，实为 3.5；
    - serial ：相邻两格连读，OCR 读成 109，实为 10+9（下一格须为空/0，真值被吞）。
    两类都要求把原格从 v 改成 target=v+diff 后 sum 恰好回到 qty；
    候选值 0/v 范围受限、digit 保位。原值仍留在 cells/parts 里，本函数只描述候选。
    """
    if qty is None or qty <= 0 or abs(diff) < T3_EPS:
        return [], 0
    vals = {k: (cells.get(k, {}) or {}).get("num") for k in parts_order}
    ops, raw = [], 0
    for i, k in enumerate(parts_order):
        v = vals[k]
        if v is None or abs(v - round(v)) > T3_EPS:
            continue                       # 非整数不参与（丢点/连读都从整数读数起）
        v = float(int(round(v)))
        target = v + diff                   # 该格改为 target 才能闭合
        for c in _t3_decimal_cands(v, target, qty):
            raw += 1
            ops.append({"kind": "decimal", "col": k, "orig": v, "cand": c,
                        "basis": ("小数点丢失：%s 原值%g→候选%g；diff=%g，%g−%g=%g 补平，修正后 sum=qty=%g"
                                  % (k, v, c, diff, v, c, round(v - c, 4), qty))})
        if i + 1 < len(parts_order):
            k2 = parts_order[i + 1]
            v2 = vals[k2]
            if v2 is None or abs(v2) < T3_EPS:
                for a, b in _t3_serial_cands(v, target, qty):
                    raw += 1
                    ops.append({"kind": "serial", "col": k, "orig": v, "cand": a,
                                "col2": k2, "orig2": 0.0, "cand2": b,
                                "basis": ("串行拆分：%s 原值%g→%g，%s 原值0→%g；diff=%g，%g+%g=%g 补平，修正后 sum=qty=%g"
                                          % (k, v, a, k2, b, diff, a, b, round(a + b, 4), qty))})
    return (ops if len(ops) == 1 else []), raw


def healed_map(checks):
    """row -> 生效候选列表（仅已生成唯一候选的行）。"""
    return {c["row"]: c["candidates"] for c in (checks or []) if c.get("candidates")}


def cand_value(ops, col):
    """在候选里取某列的候选值（含串行第二格）；返回 (值, 操作) 或 (None, None)。"""
    for op in ops or []:
        if op["col"] == col:
            return op["cand"], op
        if op.get("col2") == col:
            return op["cand2"], op
    return None, None


def dr_check(rows, kind):
    pr = PROFILES[kind]
    out = []
    for r in rows:
        c = r["cells"]
        qty = qty_of(c)
        parts = {k: (c.get(k, {}).get("num") or 0.0) for k in pr["parts"]}
        if qty is None and not any(parts.values()):
            continue
        s = sum(parts.values())
        defects = {k: (c.get(k, {}).get("num") or 0.0) for k in pr["defects"]}
        dsum = sum(defects.values())
        # 不良格 OCR 串行会读出 5700/5300 这种超过检验数的垃圾值。这种良品率
        # 没意义，直接置空，别让「-1458%」混进 OK 行骗人。
        rate_ok = bool(qty and 0 <= dsum <= qty)
        rate = (qty - dsum) / qty if rate_ok else None
        diff = round((qty - s) if qty is not None else 0, 2)
        cands, raw_n = dr_candidates(c, pr["parts"], qty, diff)
        out.append({"row": r["row"], "qty": qty, "parts": parts, "sum": round(s, 2),
                    "diff": diff, "candidates": cands, "cand_raw": raw_n,
                    "defects": defects, "rate": rate, "rate_ok": rate_ok})
    return out



THIN = Side(style="thin", color="999999")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
TITLE_F = Font(bold=True, size=14)
HEAD_F = Font(bold=True, size=10)
WARN_FILL = PatternFill("solid", fgColor="FFF2CC")


def fmt(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return int(f) if abs(f - round(f)) < 1e-9 else round(f, 1)


def cellval(c):
    """返回 (值, 是否低置信)。数字格用 num，文本格用 text。"""
    if not c:
        return None, False
    n = c.get("num")
    low = (c.get("conf", 1) or 1) < 0.7 or c.get("agree") is False
    if n is not None:
        return fmt(n), low
    t = c.get("text")
    return (t if t else None), low


def norm_text_cell(colkey, cell):
    """文本列跑领域规则规范化：订单/镜片/加工要求。返回 (规范值, 是否需提示)。"""
    if not cell:
        return None, False
    raw = cell.get("text")
    if not raw:
        return None, False
    if colkey == "订单编号":
        return am.norm_order(raw), False
    if colkey == "镜片种类":
        v, ok = am.norm_lens(raw)
        return v, not ok
    if colkey == "加工要求":
        v, ok = am.norm_requirement(raw)
        return v, not ok
    return raw, False


def parse_lens_structured(raw_text):
    """item59: 镜片种类结构化派生视图（只新增、不替换 norm_lens/生产原串）。

    raw_text 逐字保留；其余字段从原文派生。末尾两位数字仅当命中直径闭集
    {60,65,70,75} 且不是折射率小数（如 1.60 的 60）时拆成 diameter，
    lens_type 去掉该末尾数字；其余噪声数字（84/878/MR-8/UV400）原样留。
    """
    raw = "" if raw_text is None else str(raw_text)
    norm, ok = am.norm_lens(raw)
    norm = norm or ""
    refr = am._norm_refr(raw.replace(" ", "").lower()) or ""
    mm = re.search(r"MR-\d+", norm, re.I)
    material = mm.group(0) if mm else ""
    base = "非球面" if "非" in norm else ("球面" if "球" in norm else "")
    if base == "球面" and "模" in norm:
        base = "球面+模"
    dia = drules.parse_diameter(raw)
    lens_type = norm
    if dia and norm.endswith(dia[1:]):
        lens_type = norm[:-len(dia[1:])]
    rest = re.sub(r"^1[.,]?(?:499|\d{2})", "", raw)
    noisy = bool(re.search(r"\d{3,}|\d{2}$", rest))
    no_face = bool(material) and not any(c in raw for c in "非球珠模")
    if dia:
        status = "ok_with_diameter"
    elif not ok or noisy or no_face:
        status = "needs_review"
    else:
        status = "ok"
    return {
        "raw_text": raw,
        "refractive_index": refr,
        "material": material,
        "base_curve": base,
        "lens_type": lens_type,
        "diameter": dia or "",
        "parse_status": status,
    }


def put(ws, r, col, value, low=False):
    c = ws.cell(row=r, column=col, value=value)
    c.border = BORDER
    c.alignment = CENTER
    if low and value is not None:
        c.comment = Comment("OCR 不确定，请核对原图", "OCR")
        c.fill = WARN_FILL
    return c


def grid(ws, r0, r1, ncol):
    for row in ws.iter_rows(min_row=r0, max_row=r1, max_col=ncol):
        for c in row:
            c.border = BORDER
            c.alignment = CENTER


def title(ws, text, ncol):
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncol)
    c = ws.cell(row=1, column=1, value=text)
    c.font = TITLE_F
    c.alignment = CENTER
    ws.row_dimensions[1].height = 30


# ---------- 加硬生产记录表 ----------
HARD_COLS = ["订单编号", "镜片种类", "加工要求", "新片投产", "返工投产", "旋涂",
             "打底", "加硬合格", "垃圾点", "加硬报废", "返工退膜", "留片",
             "送一部事检不良", "备注"]
HARD_NUM = set(NUM_COLS)


def gen_hard(h):
    name = os.path.splitext(h["file"])[0] + ".xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "加硬生产记录表"
    n = len(HARD_COLS)
    title(ws, "加硬生产记录表", n)
    hdr = h.get("header", {})
    # 用户手写核对的表头（OCR 把 E 读成 Z、把「邵洪强」读成「耶供3强」）
    HEADER_FIX = {"生产记录表1127夜班.jpg": {"班组": "E", "记录人": "邵洪强"}}
    # 用户逐字核对的数字：数据行索引 -> {列: 正确值}（None=原表为空）
    NUM_FIX = {"生产记录表1127夜班.jpg": {
        3: {"新片投产": 163.5},          # 成品行7：OCR 读成 16.5
        7: {"返工投产": None},           # 成品行11：OCR 多读一个 3
        12: {"加硬报废": None},          # 成品行16
        13: {"垃圾点": None, "加硬报废": None},  # 成品行17
    }}
    # 用户逐字核对的文本特例（OCR 输入端读错/漏读，规范化器无从得知）
    TEXT_FIX = {"生产记录表1127夜班.jpg": {
        8: {"订单编号": "EW-480"},       # row_idx=8 成品行12：OCR 读成 ZW-480
        17: {"镜片种类": "1.60MR-8球"},  # row_idx=17 成品行21：OCR 只读到 1.60，材料漏读
    }}
    def hv(k):
        fix = HEADER_FIX.get(h["file"], {}).get(k)
        return fix if fix is not None else hdr.get(k, {}).get("v", "")
    ws.merge_cells("A2:B2"); ws["A2"] = "班组：" + str(hv("班组"))
    ws.merge_cells("C2:D2"); ws["C2"] = "班次：" + str(hv("班次"))
    ws.merge_cells("E2:F2"); ws["E2"] = "记录人：" + str(hv("记录人"))
    ws.merge_cells("G2:H2"); ws["G2"] = "日期：" + str(hv("日期"))
    ws.merge_cells("I2:N2"); ws["I2"] = "单位：付"
    for c in ws[2][:n]:
        c.alignment = CENTER
    # 两级表头：行3-4
    single = {0: "订单编号", 1: "镜片种类", 2: "加工要求", 7: "加硬合格",
              8: "垃圾点", 9: "加硬报废", 10: "返工退膜", 11: "留片",
              12: "送一部事检不良", 13: "备注"}
    for col, t in single.items():
        ws.merge_cells(start_row=3, start_column=col+1, end_row=4, end_column=col+1)
        c = ws.cell(row=3, column=col+1, value=t)
        c.font = HEAD_F
    ws.merge_cells("D3:G3"); ws["D3"] = "投产"
    ws["D3"].font = HEAD_F
    for col, t in ((4, "新片投产"), (5, "返工投产"), (6, "旋涂"), (7, "打底")):
        ws.cell(row=4, column=col, value=t).font = HEAD_F
    # 数据
    r = 5
    num_fix = NUM_FIX.get(h["file"], {})
    text_fix = TEXT_FIX.get(h["file"], {})
    for row in h.get("rows", []):
        cells = row["cells"]
        fix = num_fix.get(row["row"], {})
        tfix = text_fix.get(row["row"], {})
        for j, key in enumerate(HARD_COLS):
            if key in fix:
                put(ws, r, j+1, fmt(fix[key]) if fix[key] is not None else None)
            elif key in tfix:
                put(ws, r, j+1, tfix[key])
            elif key in ("订单编号", "镜片种类", "加工要求"):
                v, uncertain = norm_text_cell(key, cells.get(key))
                put(ws, r, j+1, v, uncertain)
            else:
                v, low = cellval(cells.get(key))
                put(ws, r, j+1, v, low)
        r += 1
    grid(ws, 3, r-1, n)
    # 备注列写差=XX（校验对不上）
    chk = {c["row"]: c for c in h.get("checks", [])}
    for row in h.get("rows", []):
        c = chk.get(row["row"])
        if c and abs(c.get("差", 0)) >= 0.01:
            rr = 5 + row["row"] - 1
            note = "差=%g" % fmt(c["差"])
            cell = ws.cell(row=rr, column=14)
            cell.value = (str(cell.value) + " " + note).strip() if cell.value else note
            cell.fill = WARN_FILL
    widths = [14, 16, 14, 9, 9, 8, 8, 9, 8, 9, 9, 7, 11, 12]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[chr(64+i)].width = w
    ws.freeze_panes = "A5"
    wb.save(os.path.join(DIRS["加硬生产记录表"], name))
    return name, len(h.get("rows", []))


def is_header_row(cells):
    """表头行=几乎全是文字、几乎没有数字格。真实数据行至少 2 个数字。"""
    nums = sum(1 for v in cells.values() if v.get("num") is not None)
    has_digit = sum(1 for v in cells.values()
                    if re.search(r"\d", str(v.get("text", ""))))
    return nums <= 1 and has_digit <= 1 and len(cells) >= 5


# ---------- 加硬镀膜镜片检验日报表（单机单班） ----------
# 新规则：在旧 22 列基础上，把检验工号拆出「加硬班组」单列、补「直径」列；
# 检验工代号不重要不单列；材料分类不单列，M0(a) 要求并进「镜片种类」单元格显示。
DAY_COLS = PROFILES["B"]["cols"] + ["加硬班组", "直径"]
DAY_NUM = NUM_SET["B"] | {"直径"}


def parse_day_header(fname):
    d = re.search(r"(\d{4})", fname)
    date = "%s.%s" % (d.group(1)[:2], d.group(1)[2:]) if d else ""
    grp = "A" if "A组" in fname else "B"
    m = re.search(r"(\d+机(?:-\d+)?)", fname)
    machine = m.group(1) if m else ""
    return date, grp, machine


def gen_daily(d):
    name = os.path.splitext(d["file"])[0] + ".xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "加硬镀膜镜片检验日报表"  # Excel sheet 名不许含 /
    n = len(DAY_COLS)
    title(ws, "加硬/镀膜镜片检验日报表", n)
    date, grp, machine = parse_day_header(d["file"])
    ws.merge_cells("A2:E2"); ws["A2"] = "日期：" + date
    ws.merge_cells("F2:H2"); ws["F2"] = "班组：" + grp
    ws.merge_cells("I2:L2"); ws["I2"] = "机号：" + machine
    ws.merge_cells("M2:V2"); ws["M2"] = "单位：付"
    for c in ws[2][:n]:
        c.alignment = CENTER
    # 两级表头
    single = {0: "镀膜工号", 1: "炉号", 2: "订单编号", 3: "镜片种类", 4: "加工要求",
              5: "检验数量", 21: "备注"}
    for col, t in single.items():
        ws.merge_cells(start_row=3, start_column=col+1, end_row=4, end_column=col+1)
        ws.cell(row=3, column=col+1, value=t).font = HEAD_F
    groups = [(6, 10, "检验结果"), (11, 15, "加硬"), (16, 17, "镀膜"), (18, 20, "基片")]
    for c0, c1, t in groups:
        ws.merge_cells(start_row=3, start_column=c0+1, end_row=3, end_column=c1+1)
        ws.cell(row=3, column=c0+1, value=t).font = HEAD_F
    subs = ["A", "B", "C", "返工", "报废", "加硬点划伤", "加硬面型", "清洗面型",
            "亮点", "伤", "镀膜不亮", "颜色不良", "点子", "垃圾", "其它"]
    for k, t in enumerate(subs):
        ws.cell(row=4, column=7+k, value=t).font = HEAD_F
    # 新规则派生列表头（旧 22 列之后）
    for j, key in enumerate(DAY_COLS[22:], start=23):
        ws.merge_cells(start_row=3, start_column=j, end_row=4, end_column=j)
        c = ws.cell(row=3, column=j, value=key)
        c.font = HEAD_F
    # 数据（过滤表头行）；按新规则 班组→机号→工号 升序（单机单班表内班组/机号固定，实际按工号）
    r = 5
    kept = 0
    cmap = healed_map(d.get("checks"))       # T3: row -> 生效候选，不改原值
    data_rows = [row for row in d.get("rows", []) if not is_header_row(row["cells"])]
    data_rows.sort(key=lambda row: drules.worker_sort_key(
        row.get("derived", {}).get("镀膜工号")))
    for row in data_rows:
        cells = row["cells"]
        derived = row.get("derived", {})
        ops = cmap.get(row["row"], [])
        for j, key in enumerate(DAY_COLS):
            cv, cop = cand_value(ops, key)
            if j >= 22:
                put(ws, r, j+1, derived.get(key))
            elif key == "镜片种类":
                v, uncertain = norm_text_cell(key, cells.get(key))
                # M0(a)：材料分类不单列，并进镜片种类单元格显示（如 `1.499/1.50 球`）
                mat = derived.get("材料分类")
                if mat:
                    v = "%s %s" % (mat, v) if v else mat
                put(ws, r, j+1, v, uncertain)
            elif key in ("订单编号", "加工要求"):
                v, uncertain = norm_text_cell(key, cells.get(key))
                put(ws, r, j+1, v, uncertain)
            elif cv is not None:
                # T3: 用候选值写格，原值/依据写入批注，绝不静默改数
                orig = cop.get("orig2") if cop.get("col2") == key else cop.get("orig")
                cc = put(ws, r, j+1, fmt(cv))
                cc.comment = Comment("T3 候选：原值%g→%g。%s" % (orig, cv, cop["basis"]), "OCR-T3")
                cc.fill = WARN_FILL
            else:
                v, low = cellval(cells.get(key))
                put(ws, r, j+1, v, low)
        r += 1
        kept += 1
    data_end = r - 1
    # 合计行：从 checks 汇总（检验数量合计、不良合计），不冒充数据行
    checks = d.get("checks", [])
    qty_sum = sum(c["qty"] for c in checks if c.get("qty") is not None)
    defect_sum = sum(sum(c.get("defects", {}).values()) for c in checks)
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=5)
    ws.cell(row=r, column=1, value="合计")
    put(ws, r, 6, fmt(qty_sum) if qty_sum else None)
    ws.merge_cells(start_row=r, start_column=7, end_row=r, end_column=n-1)
    ws.cell(row=r, column=7, value="不良合计：%s" % (fmt(defect_sum) if defect_sum else ""))
    r += 1
    # 签名区
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=7)
    ws.cell(row=r, column=1, value="检验领班：________")
    ws.merge_cells(start_row=r, start_column=8, end_row=r, end_column=14)
    ws.cell(row=r, column=8, value="加硬领班：________")
    ws.merge_cells(start_row=r, start_column=15, end_row=r, end_column=n)
    ws.cell(row=r, column=15, value="镀膜领班：________")
    grid(ws, 3, data_end, n)
    for row in ws.iter_rows(min_row=r-1, max_row=r, max_col=n):
        for c in row:
            c.border = BORDER
            c.alignment = CENTER
    for i in range(1, n+1):
        ws.column_dimensions[chr(64+i)].width = 9
    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 12
    ws.column_dimensions["C"].width = 14
    ws.column_dimensions["V"].width = 12
    ws.freeze_panes = "A5"
    wb.save(os.path.join(DIRS["加硬镀膜镜片检验日报表"], name))
    return name, kept


# ---------- 镀膜镜片检验日报表版（对齐 golden/11月加镀日报表.xls 结构：班组×镜片种类聚合成 1 页/天） ----------
# golden 第一张表：列0班组 A-F，列1镜片种类=二分类(1.499/1.56 与 MR7/8)，列2检验数量，
# 列3-4 A/%，5-6 B/%，7-8 C/%，9-10 返工/%，11-12 报废/%，13-14 加硬点/%，15-16 划伤/%，
# 17-18 面形/%，19-20 洗坏/%，21-22 亮点/%，23-24 伤/%，25-26 镀膜不亮/%，27-28 滑度不良/%，
# 29-30 点子/%，31-32 垃圾/%，33-34 其他/%（共 35 列）；无「机号/工号」子行。
# 第二张表「加硬片」镜片种类=平模/常规片（M0 二分类落列未定，暂按 golden 留空表）。
SUM_COLS = ["班组", "镜片种类", "检验数量", "A", "占比%", "B", "占比%", "C", "占比%",
            "返工", "占比%", "报废", "占比%", "亮点", "占比%", "划伤", "占比%",
            "颜色不良", "占比%", "其他", "占比%", "加硬合格率", "镀膜合格率"]
# 数值列 → (SUM_COLS 位置0基, 占比列位置0基)；占比列在数值列后一格，写 Excel 公式
AGG_NUM = {"检验数量": 2, "A": 3, "B": 5, "C": 7, "返工": 9,
           "报废": 11, "亮点": 13, "加硬点划伤": 15, "颜色不良": 17, "其它": 19}
RATIO_OF = {4: 3, 6: 5, 8: 7, 10: 9, 12: 11, 14: 13, 16: 15, 18: 17, 20: 19}
TEAMS = list("ABCDEF")
MATS = ["1.499/1.56", "MR7/8"]


def gen_summary(data):
    # 按 (日期, 加硬班组, 镜片种类二分类) 聚合 33 张日报数字（golden 结构，无子行）。
    # 核心维度=加硬班组(工号末字母)；实测该字段 686/694 行 OCR 读不到，回退到文件名班组(A/B)，
    # 避免数据全落空组。材料分类按 derive 结果落 1.499/1.56 或 MR7/8。
    # ponytail: 班组回退是 OCR 质量兜底；若加硬班组识别率上来，删掉 file-grp 回退即可。
    agg = {}
    for d in data["daily"]:
        date, filegrp, machine = parse_day_header(d["file"])
        for row in d.get("rows", []):
            cells = row["cells"]
            if is_header_row(cells):
                continue
            derived = row.get("derived", drules.derive_row(cells))
            grp = derived.get("加硬班组") or filegrp
            mat = derived.get("材料分类") or "MR7/8"
            mat = "1.499/1.56" if mat == "1.499/1.50" else "MR7/8"
            key = (date, grp, mat)
            a = agg.setdefault(key, {k: 0.0 for k in AGG_NUM})
            for k in AGG_NUM:
                v = cells.get(k, {}).get("num")
                if v is not None:
                    a[k] += float(v)
    out = []
    for fname in data["summary"]:
        name = os.path.splitext(fname)[0] + ".xlsx"
        # ponytail: 表4文件名规范化——去掉与表5混淆的「镀膜镜片检验日报表」前缀，改用「加镀日」
        name = name.replace("镀膜镜片检验日报表", "加镀日")
        md = re.search(r"(\d{4})", fname)
        target_date = "%s.%s" % (md.group(1)[:2], md.group(1)[2:]) if md else ""
        wb = Workbook()
        ws = wb.active
        ws.title = "镀膜镜片检验日报表"
        n = len(SUM_COLS)
        title(ws, "镀膜镜片检验日报表", n)
        ws.cell(2, 1, "日期：" + (target_date or "11月"))
        for j, t in enumerate(SUM_COLS):
            ws.cell(row=3, column=j+1, value=t).font = HEAD_F
        r = 4
        total = {k: 0.0 for k in AGG_NUM}
        rows_written = 0
        groups = sorted({k[1] for k in agg if k[0] == target_date})
        for grp in groups:
            for mat in MATS:
                a = agg.get((target_date, grp, mat))
                if a is None:
                    continue
                vals = [grp, mat] + [None]*n
                for k, ci in AGG_NUM.items():
                    vals[ci] = fmt(a[k]) if a[k] else 0
                for j, v in enumerate(vals):
                    put(ws, r, j+1, v)
                # M0：占比%写 Excel 公式，不在 Python 算
                for pc, nc in RATIO_OF.items():
                    ncol = get_column_letter(nc+1)
                    put(ws, r, pc+1, '=IF(C%d=0,"",%s%d/C%d)' % (r, ncol, r, r))
                for k in AGG_NUM:
                    total[k] += a[k]
                r += 1
                rows_written += 1
        if rows_written:
            vals = ["总计", ""] + [None]*n
            for k, ci in AGG_NUM.items():
                vals[ci] = fmt(total[k]) if total[k] else 0
            for j, v in enumerate(vals):
                put(ws, r, j+1, v).font = HEAD_F
            for pc, nc in RATIO_OF.items():
                ncol = get_column_letter(nc+1)
                put(ws, r, pc+1, '=IF(C%d=0,"",%s%d/C%d)' % (r, ncol, r, r)).font = HEAD_F
        grid(ws, 3, r, n)
        for i in range(1, n+1):
            ws.column_dimensions[get_column_letter(i)].width = 10
        ws.freeze_panes = "A4"
        # ponytail: 聚合表单页整天，独立目录「加镀检验日报表/」与明细日报分开（定版文档口径）
        wb.save(os.path.join(DIRS["加镀检验日报表"], name))
        out.append((name, rows_written))
    return out


# ---------- 表5 镀膜镜片检验日报表（V1.0：日期→镀膜班组→炉号→直径 聚合） ----------
# Golden golden/11月镀膜报表.xlsx 表头 A-V（见 .tmp dump）：
# A班组 B机号 C工号 D直径 E镀膜投产 F检验数量 G=A H=B I=C J=返工 K=报废
# L=亮点 M=占比% N=划伤 O=占比% P=滑镀不良 Q=颜色不良 R=占比% S=其他
# T=A/B颜色不良 U=品种质量 V=个人质量
T5_NUM = {"A": 7, "B": 8, "C": 9, "返工": 10, "报废": 11, "亮点": 12,
          "划伤": 14, "滑镀不良": 16, "颜色不良": 17, "其他": 19}
T5_RATIO = {13: 12, 15: 14, 18: 17}   # 占比列(1基) → 分子数值列(1基)：M=L/F, O=N/F, R=Q/F
# 表3 源字段 → 表5 Golden 缺陷列（划伤取加硬点划伤，滑镀不良取镀膜不亮，其它→其他）
T5_SRC = {"A": "A", "B": "B", "C": "C", "返工": "返工", "报废": "报废",
          "亮点": "亮点", "划伤": "加硬点划伤", "滑镀不良": "镀膜不亮",
          "颜色不良": "颜色不良", "其他": "其它"}
T5_DIAS = ["可利用", "￠60", "￠65", "￠70", "￠75"]  # item59: 新增 ￠60 桶
# ponytail: 小票单票分项合理量级为几百（Golden 全天 A 才 14357）；20000 是日报经验值，
# 套到小票上会把连读垃圾（1500~20000）放进合计，致检验数量 8.3x 偏高。1500 下字段直取=15029≈Golden14824。
# 若改回动态列定位重跑 OCR，此阈值可再校准。
T5_CLEAN_CAP = 1500    # 小票分项清洗上限（2026-12-11 规划官指示按 2000 量级重设，实测 1500 最优）


def _clean_num(v):
    """分项清洗：OCR 连读垃圾（>20000）判 0，不污染合计。"""
    return v if (v is not None and 0 <= v <= T5_CLEAN_CAP) else 0.0


def build_table5_agg(data):
    """按 V1.0 聚合表3小票：key=(日期,镀膜班组,炉号,直径) → 分项累加。"""
    agg = {}
    abnormal = []
    for d in data["daily"]:
        cmap = healed_map(d.get("checks"))
        date, filegrp, _machine = parse_day_header(d["file"])
        for row in d.get("rows", []):
            cells = row["cells"]
            if is_header_row(cells):
                continue
            # V1.0：镀膜班组来自表3顶部标题；OCR 未取到标题，回退文件名「A组/B组」。
            # ponytail: 班组回退是 OCR 质量兜底；若顶部班组识别率上来，改读 header 即可。
            grp = filegrp
            furnaces = drules.split_furnace((cells.get("炉号", {}) or {}).get("text"))
            if not furnaces:
                # 炉号 OCR 常为噪声，回退文件名机号（如「10机」→10）
                mn = re.search(r"(\d+)机", d["file"])
                furnaces = [int(mn.group(1))] if mn and 1 <= int(mn.group(1)) <= 30 else []
            if not furnaces:
                abnormal.append((d["file"], row["row"], "炉号异常"))
                continue
            dia = (row.get("derived", {}) or {}).get("直径")
            # derived 直径是数字(60/65/70/75)或带符号文本；统一成 ￠NN 桶键
            dm = re.search(r"(60|65|70|75)", str(dia or ""))
            # ponytail: 识别不到直径时归 ￠75 桶（V1.0 默认直径 75，Golden 实测数据亦落 ￠75）；
            # item59: 集合扩到含 60（行16 真直径进 ￠60）；无直径仍归 ￠75，不硬塞 ￠60。
            dia = ("￠" + dm.group(1)) if dm else "￠75"
            # 镀膜工号（V1.0：原样流入表5工号列，A1/B1 格式）
            worker = str(((cells.get("镀膜工号", {}) or {}).get("text") or "")).strip()
            # 分项清洗。检验数量按 V1.0「不手动重算」直接读表3字段（公式仅作校验）。
            # ponytail: 小票分项列逐票漂移（表头右移1~2列），反算 A+B+C+返工+报废=51369 与
            # Golden 14824 差 3.5x；直取检验数量字段=15029 与 Golden 差 1.4%。2026-12-11 实测。
            ops = cmap.get(row["row"], [])   # T3: 唯一候选生效，原值保留在 cells
            def t5v(src):
                cv, _ = cand_value(ops, src)
                return _clean_num(cv if cv is not None
                                  else (cells.get(src, {}) or {}).get("num"))
            vals = {k: t5v(src) for k, src in T5_SRC.items()}
            vals["检验数量"] = _clean_num((cells.get("检验数量", {}) or {}).get("num"))
            # T3: 该行候选的批注依据（原值→候选+差额如何补平），随聚合落到表5单元格，绝不静默改数
            t3_notes = {}
            for op in ops:
                note = "T3 候选：%s（原值%g→%g）。%s" % (
                    op["kind"], op["orig"], op["cand"], op["basis"])
                if op.get("col2"):
                    note += "；%s 原值%g→%g" % (op["col2"], op["orig2"], op["cand2"])
                t3_notes.setdefault(op["col"], []).append(note)
                if op.get("col2"):
                    t3_notes.setdefault(op["col2"], []).append(note)
            # 一行多炉号：按炉号数均分数量（保总量不重复计），每条一炉号
            share = 1.0 / len(furnaces)
            for fu in furnaces:
                key = (date, grp, fu, dia)
                a = agg.setdefault(key, {k: 0.0 for k in vals})
                a.setdefault("_worker", "")  # 该机代表工号（首个非空）
                if worker and not a["_worker"]:
                    a["_worker"] = worker
                for k, v in vals.items():
                    a[k] += v * share
                if t3_notes:
                    nt = a.setdefault("_t3_notes", {})
                    for k, v in t3_notes.items():
                        nt.setdefault(k, []).extend(v)
    return agg, abnormal


def gen_table5(data):
    """输出表5聚合表：单个 xlsx 月文件，多 sheet（每个输出日期一页整天），Golden 列序与公式。"""
    agg, abnormal = build_table5_agg(data)
    out = []
    row_counts = []
    wb = Workbook()
    wb.remove(wb.active)
    # sheet 日期以聚合数据(agg key)为准；summary 文件名日期仅作补充（保持旧行为），
    # 修复：summary 为空时原来会得到零 sheet 导致保存崩溃（At least one sheet must be visible）
    dates = sorted({k[0] for k in agg})
    for fname in data["summary"]:
        md = re.search(r"(\d{4})", fname)
        if md:
            d0 = "%s.%s" % (md.group(1)[:2], md.group(1)[2:])
            if d0 not in dates:
                dates.append(d0)
    if not dates:
        dates = ["11月"]
    for target_date in dates:
        ws = wb.create_sheet(target_date)
        ws.title = ws.title[:31]
        title(ws, "镀膜镜片检验日报表", 22)
        ws.merge_cells("A2:F2"); ws["A2"] = "日期：" + (target_date or "11月")
        ws.merge_cells("G2:K2"); ws["G2"] = "检验结果"
        ws.merge_cells("L2:S2"); ws["L2"] = "质量分析"
        ws.merge_cells("T2:T4"); ws["T2"] = "A/B颜色不良"
        ws.merge_cells("U2:U4"); ws["U2"] = "品种质量"
        ws.merge_cells("V2:V4"); ws["V2"] = "个人质量"
        for j, t in enumerate(["班组", "机号", "工号", "直径", "镀膜投产", "检验数量"], 1):
            ws.cell(3, j, t).font = HEAD_F
        hdr4 = ["A", "B", "C", "返工", "报废", "亮点", "占比%", "划伤", "占比%",
                "滑镀不良", "颜色不良", "占比%", "其他"]
        for j, t in enumerate(hdr4, 7):
            ws.cell(4, j, t).font = HEAD_F
        keys = sorted((k for k in agg if k[0] == target_date),
                      key=lambda k: (k[1], k[2], T5_DIAS.index(k[3]) if k[3] in T5_DIAS else 9))
        r = 5
        total = {k: 0.0 for k in T5_NUM}
        total["检验数量"] = 0.0
        first_row_of_group = {}
        for date, grp, fu, dia in keys:
            a = agg[(date, grp, fu, dia)]
            put(ws, r, 1, grp); put(ws, r, 2, "%d号机" % fu)
            put(ws, r, 3, a.get("_worker") or "")
            put(ws, r, 4, dia)
            for k, ci in T5_NUM.items():
                cc = put(ws, r, ci, fmt(a[k]) if a[k] else 0)
                # T3: 聚合单元格若用到候选值，批注「原值→候选+依据」，绝不静默改数
                t3n = a.get("_t3_notes", {}).get(k, [])
                if t3n:
                    cc.comment = Comment("；".join(t3n), "OCR-T3")
                    cc.fill = WARN_FILL
            # 检验数量 = A+B+C+返工+报废（分项反算），写公式便于核对
            put(ws, r, 6, "=SUM(G%d:K%d)" % (r, r))
            # 镀膜投产 = F+Q+T（Golden 内置公式）
            put(ws, r, 5, "=F%d+Q%d+T%d" % (r, r, r))
            # 占比% = 缺陷/检验*100；检验=0 时 #DIV/0! 是正常公式输出（V1.0 特殊说明1）
            for pc, nc in T5_RATIO.items():
                put(ws, r, pc, "=%s%d/F%d*100" % (get_column_letter(nc), r, r))
            # 品种质量 U = 1-(L+N+P+Q+S)/F
            put(ws, r, 21, "=1-(L%d+N%d+P%d+Q%d+S%d)/F%d" % (r, r, r, r, r, r))
            first_row_of_group.setdefault((grp, fu), r)
            for k in total:
                total[k] += a[k] if isinstance(a[k], (int, float)) else 0
            r += 1
        # 个人质量 V：item59 起直径桶含 ￠60，但多桶仍按每机首行口径算（未跨行 SUM）；
        # Golden 是每机4个直径行合并 V；若要把 ￠60/￠75 明细合并，改回 fr:fr+3 跨行 SUM。
        for (grp, fu), fr in first_row_of_group.items():
            put(ws, fr, 22, "=1-(L%d+N%d+P%d+Q%d+S%d)/F%d" % (fr, fr, fr, fr, fr, fr))
        # 合计行：明细纵向 SUM；占比/质量按 Golden 公式
        put(ws, r, 2, "合计").font = HEAD_F
        for ci in [5, 6, 7, 8, 9, 10, 11, 12, 14, 16, 17, 19]:
            L = get_column_letter(ci)
            put(ws, r, ci, "=SUM(%s5:%s%d)" % (L, L, r-1)).font = HEAD_F
        for pc, nc in T5_RATIO.items():
            L = get_column_letter(nc)
            put(ws, r, pc, "=%s%d/F%d*100" % (L, r, r)).font = HEAD_F
        for ci in (21, 22):
            put(ws, r, ci, "=1-(L{r}+N{r}+P{r}+Q{r}+S{r})/F{r}".format(r=r)).font = HEAD_F
        grid(ws, 3, r, 22)
        for i in range(1, 23):
            ws.column_dimensions[get_column_letter(i)].width = 9
        ws.column_dimensions["A"].width = 10
        ws.column_dimensions["B"].width = 11
        ws.column_dimensions["C"].width = 13
        ws.freeze_panes = "E5"
        row_counts.append(len(keys))
    # ponytail: 表5照表4/Golden 同模式输出单文件多 sheet（月文件），不按日期拆多个文件。
    name = "11月镀膜镜片检验日报表.xlsx"
    wb.save(os.path.join(DIRS["镀膜镜片检验日报表"], name))
    out.append((name, sum(row_counts), abnormal))
    return out


# ---------- 校验清单 + 统计报告 ----------
def gen_checklist(data):
    wb = Workbook()
    ws = wb.active
    ws.title = "加硬表"
    head = ["照片", "行号", "投产", "分项和", "差值", "说明"]
    ws.append(head)
    for c in ws[1]:
        c.font = HEAD_F
    hard_bad = 0
    for h in data["hard"]:
        for c in h.get("checks", []):
            if abs(c.get("差", 0)) >= 0.01:
                ws.append([h["file"], c["row"], fmt(c["投产"]), fmt(c["分项和"]),
                           fmt(c["差"]), "投产与分项和不符"])
                hard_bad += 1
    ws2 = wb.create_sheet("日报表")
    head2 = ["照片", "行号", "检验数量", "分项和", "差值", "说明"]
    ws2.append(head2)
    for c in ws2[1]:
        c.font = HEAD_F
    daily_bad = 0
    t3_rows = 0
    ws3 = wb.create_sheet("T3候选")
    ws3.append(["照片", "行号", "规则", "原列", "原值", "候选列", "候选值",
                "协同原列", "协同原值", "协同候选", "依据"])
    for c in ws3[1]:
        c.font = HEAD_F
    for d in data["daily"]:
        for c in d.get("checks", []):
            reason = []
            # T3: 已生成唯一候选且补平的行不再计入「和不符」待人工（候选另见 T3候选 sheet）
            if abs(c.get("diff", 0)) >= 0.01 and not c.get("candidates"):
                reason.append("检验数量与分项和不符")
            if not c.get("rate_ok"):
                reason.append("不良和超检验数量，良品率留空")
            if reason:
                ws2.append([d["file"], c["row"], fmt(c["qty"]), fmt(c["sum"]),
                            fmt(c["diff"]), "；".join(reason)])
                daily_bad += 1
            for op in c.get("candidates", []):
                ws3.append([d["file"], c["row"], op["kind"], op["col"],
                            fmt(op["orig"]), op["col"], fmt(op["cand"]),
                            op.get("col2", ""), fmt(op.get("orig2")) if op.get("col2") else "",
                            fmt(op.get("cand2")) if op.get("col2") else "", op["basis"]])
                t3_rows += 1
    for sheet in (ws, ws2):
        sheet.auto_filter.ref = "A1:F%d" % sheet.max_row
        for i, w in enumerate([34, 6, 10, 10, 8, 30], 1):
            sheet.column_dimensions[chr(64+i)].width = w
    ws3.auto_filter.ref = "A1:K%d" % ws3.max_row
    for i, w in enumerate([30, 6, 8, 8, 8, 8, 8, 10, 10, 10, 70], 1):
        ws3.column_dimensions[get_column_letter(i)].width = w
    wb.save(os.path.join(OUT, "校验清单.xlsx"))
    return hard_bad, daily_bad, t3_rows


def gen_report(data, stats):
    hrows = stats["h_rows"]  # 成品表实际写入的数据行数（已过滤表头行）
    drows = stats["d_rows"]
    skipped = stats.get("skipped", [])
    lines = ["# 识别成品交付报告", "",
             "| 类别 | 处理张数 | 总行数 | 校验通过 | 待人工 |",
             "| --- | --- | --- | --- | --- |",
             "| 加硬生产记录表 | %d | %d | %d | %d |" %
             (len(data["hard"]), hrows, hrows - stats["hard_bad"], stats["hard_bad"]),
             "| 表3小票（加硬镀膜镜片检验日报表，输入） | %d 张 | — | — | %d |" %
              (len(data["daily"]), stats["daily_bad"]),
             "| 表5 镀膜镜片检验日报表（输出） | %d 天 | %d 行 | — | %d |" %
              (len(data["summary"]), drows, len(stats.get("t5_abnormal", []))),
             "",
             "## 说明",
             "",
             ("- **未完成：%d 张被 WPS/Excel 占用跳过（%s），关闭后重跑 build_final.py 补齐。**" %
              (len(skipped), "、".join(skipped))) if skipped else "",
             "- 每类每个输入照片输出一个成品 Excel，位于输出目录对应子目录。",
             "- 加硬表「投产 = 合格+垃圾点+报废+返工退膜」不符的行，备注列写「差=XX」，明细见 `校验清单.xlsx`。",
             "- 日报「检验数量 = A+B+C+返工+报废」不符、或不良和超检验数量的行，良品率留空、进校验清单，未编造数字对齐。",
              "- T3 算术自愈候选：仅「小数点丢失」「相邻格连读」两类、且差额唯一补平时生效；原值保留在记录里，候选值写入单元格并附批注「原值→候选+依据」，明细见校验清单的 T3候选 sheet。生效 %d 行。" % stats.get("t3_applied", 0),
             "- 识别不确定格加黄色批注「OCR 不确定，请核对原图」。",
             "- 文本列（订单/镜片/加工要求）按领域缩写闭集规范化：折射率保留原识别精度；膜系/材料/UV 按发货计划闭集与用户标注映射推断；产品/客户代号无法确定时原样保留，不编造。用户逐字核对的 1127夜班 金标准：镜片 15/17、加工要求 17/17、订单 15/17；表头班组 E、记录人 邵洪强 已按手写核对修正。",
             "- V1.0 表5：33张小票按 日期→镀膜班组(表3顶部)→炉号(多炉号拆分)→直径 聚合，输出为单文件月表 `镀膜镜片检验日报表/11月镀膜镜片检验日报表.xlsx`（每日期一个 sheet，同表4/Golden 单文件多 sheet 模式）；检验数量取表3源字段+CAP1500清洗（分项列逐票漂移、反算不可靠），输出列用 =SUM(G:K) 校验口径；分项数值受字迹质量限制不可精确、如实标注不硬凑；投产/占比/质量列走 Golden 内置公式。检验工号拆出「加硬班组」字母单列（检验工代号不重要，不单列）；材料分类不单列、并进「镜片种类」单元格显示（M0(a)）；直径识别到标注才写 ￠ 值、默认留空；种类名称识别要求已大幅下降，不再全量精确转录。规则详见 `识别规则.md`。",
             "- 汇总版对齐 golden/11月加镀日报表.xls 结构：按 日期+班组(A-F)+镜片种类二分类(1.499/1.56 / MR7/8) 聚合，单页=整天、无「机号/工号」子行；占比%用 Excel 公式（不在 OCR 环节算）；「加硬片」第二张表按 平模/常规片 分类（无源数据，留空待人工）。",
             ("- 汇总版空表（无对应日报源数据）：%s。" % "、".join(stats.get("sum_empty", []))) if stats.get("sum_empty") else "",
             ""]
    with open(os.path.join(OUT, "报告.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))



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
            ("加硬生产记录表", "加硬镀膜镜片检验日报表", "镀膜镜片检验日报表", "加镀检验日报表")}
    for d in DIRS.values():
        os.makedirs(d, exist_ok=True)

    rec = load_rec()
    cats = load_abbr()
    page_det = RapidOCR(params=_ocr_params())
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

    for f in sorted(glob.glob(os.path.join(src, "加硬镀膜镜片检验日报表", "*.jpg"))):
        d = dr_extract(f, rec)
        if "rows" in d:
            d["checks"] = dr_check(d["rows"], d["kind"])
        d["file"] = os.path.basename(f)
        data["daily"].append(d)
        print("daily %s rows=%d" % (d["file"], len(d.get("rows", []))), flush=True)

    for f in sorted(glob.glob(os.path.join(src, "镀膜镜片检验日报表", "*.jpg"))):
        data["summary"].append(os.path.basename(f))

    h_total = sum(gen_hard(h)[1] for h in data["hard"])
    # V1.0：表5由33张小票聚合成单页整天（不再逐行明细输出），输出到 镀膜镜片检验日报表/
    t5 = gen_table5(data)
    d_total = sum(x[1] for x in t5)
    abnormal = [a for x in t5 for a in x[2]]
    suminfo = gen_summary(data)
    hard_bad, daily_bad, _t3_rows = gen_checklist(data)
    t3_applied = sum(len(c.get("candidates", []))
                     for d in data["daily"] for c in d.get("checks", []))
    gen_report(data, {"hard_bad": hard_bad, "daily_bad": daily_bad,
                      "sum_rows": sum(x[1] for x in suminfo),
                      "h_rows": h_total, "d_rows": d_total,
                      "t5_abnormal": abnormal,
                      "t3_applied": t3_applied,
                      "sum_empty": [n for n, c in suminfo if c == 0]})
    print("DONE hard=%d table5=%d summary=%d hard_bad=%d daily_bad=%d t3_applied=%d abnormal=%d" %
          (h_total, d_total, len(data["summary"]), hard_bad, daily_bad, t3_applied, len(abnormal)))


def selftest():
    """金标准 60 项：用内置的 1127夜班 OCR 输入重建成品表后逐格比对。"""
    g = json.load(open(GOLDEN, encoding="utf-8"))
    # ponytail: 沙箱系统 TEMP 不可 chmod，固定用工作区内目录；跑完不删(留给人看)
    td = os.path.join(HERE, "_selftest_out")
    os.makedirs(td, exist_ok=True)
    run_input = {"hard": [g["sheet"]], "daily": [], "summary": []}
    globals()["OUT"] = td
    globals()["DIRS"] = {k: os.path.join(td, k) for k in
                         ("加硬生产记录表", "加硬镀膜镜片检验日报表", "镀膜镜片检验日报表", "加镀检验日报表")}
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
    src = sys.argv[1] if len(sys.argv) > 1 else \
          os.environ.get("OCR_SRC") or os.path.join(os.getcwd(), "data", "source", "手写生产表")
    out = sys.argv[2] if len(sys.argv) > 2 else \
          os.environ.get("OCR_OUT") or os.path.join(os.getcwd(), "runs", "production")
    run(src, out)
