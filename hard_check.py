# -*- coding: utf-8 -*-
"""加硬生产记录表：网格切格 + 逐格识别 + 算术校验 + 约束纠错。

用法:
    set PYTHONPATH=F:/WorkSpace/镀膜加硬/_pkgs
    python hard_check.py            # 跑全部加硬表
    python hard_check.py --selftest # 只跑纯逻辑单元测试（不需要 OCR）

守恒式（11.30 F班逐行实测精确闭合）:
    新片投产 + 返工投产 = 加硬合格 + 垃圾点 + 加硬报废 + 返工退膜
"""
import sys, os, json, glob, re, csv
sys.stdout.reconfigure(encoding="utf-8")

import numpy as np, cv2
from rapidocr import RapidOCR

ROOT = os.path.dirname(os.path.abspath(__file__))
IMG_DIR = os.path.join(ROOT, "_extract", "手写生产表")
ABBR_CSV = os.path.join(ROOT, "加工名称缩写.csv")

# 列序（表头从左到右）。加硬表固定 14 列 -> 15 根竖线。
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


def load_rec():
    return RapidOCR(params={"Global.use_det": False, "Global.use_cls": False,
                            "Global.use_rec": True, "Global.log_level": "error"})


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
    """手写数字清洗：去空格、全角，O/o→0，l/I→1。

    逗号有歧义： 是千位分隔符， 是小写错的小数点。实测所有合法
    读数都是 0.5 的整数倍（83 行 81 行成立，两个例外正是那两行不闭合的），
    所以按这个不变量挑：两种解释里取是 0.5 倍数的那个。 因此判 1340，
    而不是 13.4——后者让整行差 1326 且毫无提示。
    """
    if not s:
        return None
    t = s.strip().replace(" ", "").replace("，", ",").replace("。", ".").replace("·", ".")
    t = t.replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1")
    if "," not in t:
        return float(t) if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", t) else None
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


def extract(path, rec, cats=None):
    img = imread_u(path)
    ys, xs0 = lines_v2(img)
    xs, add, drop = fix_lines(xs0)
    if len(ys) < 8 or len(xs) < 8:
        return {"file": os.path.basename(path),
                "error": f"grid fail ys={len(ys)} xs={len(xs0)}"}
    rows = []
    for i in range(0, len(ys) - 1):
        cells = {}
        for j in range(min(len(COLS), len(xs) - 1)):
            y0, y1 = ys[i] + 3, ys[i + 1] - 3
            x0, x1 = xs[j] + 3, xs[j + 1] - 3
            if y1 - y0 < 10 or x1 - x0 < 10:
                continue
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
        rows.append({"row": len(rows) + 1, "cells": cells})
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


def selftest():
    """纯逻辑单元测试——用 11.30 F班真实手写表上的数字。"""
    def row(**kw):
        return {"row": 1, "cells": {k: {"num": v, "conf": 0.99, "agree": True}
                                    for k, v in kw.items()}}

    # 5 行实测闭合
    for kw in (dict(新片投产=1137, 加硬合格=1118, 垃圾点=10.5, 加硬报废=4.5, 返工退膜=4),
               dict(新片投产=1963, 加硬合格=1949.5, 加硬报废=4, 返工退膜=9.5),
               dict(新片投产=1023, 加硬合格=984, 垃圾点=14.5, 加硬报废=4, 返工退膜=20.5),
               dict(新片投产=1469.5, 加硬合格=1365.5, 加硬报废=4.5, 返工退膜=99.5),
               dict(返工投产=91, 加硬合格=58, 垃圾点=8, 加硬报废=4, 返工退膜=21)):
        r = check_arithmetic([row(**kw)])[0]
        assert r["差"] == 0, (kw, r)
        assert r["repair"] == [], r

    # 漏退膜必须被抓（旧公式 bug）。全是三视图一致的格子，无从下手 → 交人。
    r = check_arithmetic([row(新片投产=1137, 加硬合格=1118, 垃圾点=10.5, 加硬报废=4.5)])[0]
    assert r["差"] == 4
    assert r["repair"] == [], r["repair"]

    # 单数字误读 3→5：只修三视图不一致的格子
    r = check_arithmetic([row(新片投产=1137, 加硬合格=1116, 垃圾点=10.5,
                              加硬报废=4.5, 返工退膜=4)])[0]
    assert r["差"] == 2
    c = {"新片投产": {"num": 1137, "agree": True, "conf": 0.99},
         "加硬合格": {"num": 1116, "agree": False, "conf": 0.55},
         "垃圾点": {"num": 10.5, "agree": True, "conf": 0.99},
         "加硬报废": {"num": 4.5, "agree": True, "conf": 0.99},
         "返工退膜": {"num": 4, "agree": True, "conf": 0.99}}
    assert unique_repair(repair_row(c))[:3] == ("加硬合格", 1116.0, 1118.0), repair_row(c)

    # 小数点丢失：退膜 4 读成 40，差额 -36 只能靠改 40 修好
    r = check_arithmetic([row(新片投产=1137, 加硬合格=1118, 垃圾点=10.5,
                              加硬报废=4.5, 返工退膜=40)])[0]
    assert r["差"] == -36
    c = {"新片投产": {"num": 1137, "agree": True, "conf": 0.99},
         "加硬合格": {"num": 1118, "agree": True, "conf": 0.99},
         "垃圾点": {"num": 10.5, "agree": True, "conf": 0.99},
         "加硬报废": {"num": 4.5, "agree": True, "conf": 0.99},
         "返工退膜": {"num": 40, "agree": False, "conf": 0.6}}
    assert unique_repair(repair_row(c))[:3] == ("返工退膜", 40.0, 4.0), repair_row(c)

    # 三视图全一致的格子绝不被改（防篡改正确数据）
    c = {"新片投产": {"num": 1137, "agree": True, "conf": 0.99},
         "加硬合格": {"num": 1116, "agree": True, "conf": 0.99},
         "垃圾点": {"num": 10.5, "agree": True, "conf": 0.99},
         "加硬报废": {"num": 4.5, "agree": True, "conf": 0.99},
         "返工退膜": {"num": 4, "agree": True, "conf": 0.99}}
    assert repair_row(c) == [], repair_row(c)

    # 数字清洗
    assert parse_number("410.5") == 410.5
    assert parse_number("1,5") == 1.5
    assert parse_number("4lO") == 410.0
    assert parse_number("HCT") is None

    # 竖线补齐：漏一根时补在最宽 gap 中点
    assert fix_lines([0, 100, 200, 600, 700], 6) == ([0, 100, 200, 400, 600, 700], 1, 0)
    assert fix_lines([0, 100, 105, 200], 3) == ([0, 100, 200], 0, 1)

    # 镜片种类字段吸附
    cats = load_abbr()
    d = parse_lens("1.60uv-8珠", cats)
    assert d["折射率"] == (1.6, True), d
    assert d["UV"] == ("UV", True), d
    d = parse_lens("1.74uv-70", cats)
    assert d["折射率"] == (1.74, True), d
    d = parse_lens("1.67uv-10 HC", cats)
    assert d["膜系"] == ("HC", True), d
    d = parse_lens("1.60uv-8非球HC", cats)
    assert d["面型"] == ("非球面", True) and d["膜系"] == ("HC", True), d
    d = parse_lens("1.499uv400", cats)
    assert d["UV"] == ("UV400", True), d
    # 小数点丢失的折射率要能补回（手写常写 168 / 1499 / 160）
    assert parse_lens("168", cats)["折射率"] == (1.67, True)
    assert parse_lens("1499", cats)["折射率"] == (1.499, True)
    assert parse_lens("160", cats)["折射率"] == (1.6, True)
    assert parse_lens("14991400", cats)["折射率"] == (1.499, True)
    # 1.53 应吸附到 1.56 但标记为未命中（偏 1.9%，超 1%）
    d = parse_lens("1.53uv", cats)
    assert d["折射率"][0] == 1.56 and d["折射率"][1] is False, d

    print("selftest OK")


def is_hard_sheet(img):
    """加硬表：14 列（15 根竖线）+ 20~30 根横线。日报表是 19~25 根竖线。"""
    ys, xs = lines_v2(img)
    return 20 <= len(ys) <= 30 and 13 <= len(xs) <= 17


def main():
    if "--selftest" in sys.argv:
        return selftest()
    os.makedirs(os.path.join(ROOT, "_tmp"), exist_ok=True)
    rec, cats = load_rec(), load_abbr()
    files = sorted(glob.glob(os.path.join(IMG_DIR, "*.jpg")))
    all_out, tot_rows = [], [0, 0, 0, 0]     # 行, 原始闭合, 纠错后闭合, 仍有歧义
    for f in files:
        if not is_hard_sheet(imread_u(f)):
            continue
        d = extract(f, rec, cats)
        d["checks"] = check_arithmetic(d["rows"])
        all_out.append(d)
        ch = d["checks"]
        ok0 = sum(1 for c in ch if abs(c["差"]) < 0.01)
        ok1 = sum(1 for c in ch if abs(c["差"]) < 0.01 or len(c["repair"]) == 1)
        amb = sum(1 for c in ch if abs(c["差"]) >= 0.01 and len(c["repair"]) > 1)
        tot_rows[0] += len(ch); tot_rows[1] += ok0; tot_rows[2] += ok1; tot_rows[3] += amb
        print(f"\n=== {os.path.basename(f)} 行{len(ch)} 闭合{ok0} 纠错后{ok1} "
              f"歧义{amb} 线修复{d['line_fix']} ===")
        for c in ch:
            if abs(c["差"]) < 0.01:
                continue
            if len(c["repair"]) == 1:
                k, a, b, _ = c["repair"][0]
                print(f"  FIX  row{c['row']:>2} 差{c['差']:>7} {k} {a:g}->{b:g}")
            else:
                print(f"  ???  row{c['row']:>2} 差{c['差']:>7} 候选{len(c['repair'])}")
    with open(os.path.join(ROOT, "_tmp", "hard_check.json"), "w", encoding="utf-8") as fh:
        json.dump(all_out, fh, ensure_ascii=False, indent=1)
    n = tot_rows[0] or 1
    print(f"\n共 {len(all_out)} 张表 {tot_rows[0]} 行 | "
          f"原始闭合 {tot_rows[1]} ({tot_rows[1]/n:.0%}) | "
          f"纠错后 {tot_rows[2]} ({tot_rows[2]/n:.0%}) | 歧义 {tot_rows[3]}")


if __name__ == "__main__":
    main()
