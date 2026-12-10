# -*- coding: utf-8 -*-
"""领域缩写规范化：把 OCR 乱读的字母数字串吸附到真实闭集。

数据来源：
- 加工名称缩写.md（从发货计划 13080 行存货名切的 53 个缩写，6 类）
- 用户 2026-12-09 手写标注金标准（生产记录表1127夜班 行30-46）

原则（用户明确）：
1. 折射率不动（已很准）；1.6 这种两位补成 1.60。
2. 膜系/材料/UV/偏光：有闭集依据或金标准映射的替换，推断不出原样返回 + 标 uncertain。
3. 产品/客户代号（PLUS/M2/RW/HK...）无法确定，原样保留。
"""
import re, csv, os, sys
ROOT = os.path.join(getattr(sys, "_MEIPASS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")), "data")

CAT = {}
with open(os.path.join(ROOT, "加工名称缩写.csv"), encoding="utf-8-sig") as f:
    for row in csv.DictReader(f):
        a = row["缩写"].strip()
        if a:
            CAT.setdefault(row["类别"], set()).add(a)
MEMBRANE = CAT.get("镀膜膜系", set())
UVSET = CAT.get("UV截止", set())
MATERIAL = CAT.get("单体材料", set())
MODEL = CAT.get("型号代号", set())

# 真实加工要求闭集
REQ_REAL = sorted(MEMBRANE | {"PEM", "PSH", "Pm", "Ptm", "PsM", "P", "HC",
                              "HCT", "SH", "SH-HT", "PHC", "蓝SH", "特殊EMI"})
# 注意：不收录"防漏膜"——它不在发货计划闭集里，是编辑距离硬拽出来的编造。

# 金标准精确映射：OCR 串(low) -> 规范加工要求
GOLD_REQ = {
    "hci": "HCT", "psu-h7": "防雾膜PSH-HT", "防细胜psu-h7": "防雾膜PSH-HT",
    "防细胜": "防雾膜", "ptm": "PEM", "dtm": "PEM", "pz": "防雾PEM",
    "psm-h1": "PSH-HT", "pcm": "PSH", "phl": "PHC", "蓝腔ps": "蓝膜PSH",
    "sy-ht": "SH-HT", "sm-ht": "SH-HT", "w": "SH", "zn": "EMI",
    "特z": "特殊EMI", "防馏股s-ht": "防雾膜PSH-HT",
    "防消肌s4-h7": "防雾膜PSH-HT", "蓝": "蓝SH", "pem": "PEM", "psh": "PSH",
    "防雾pz": "防雾PEM",
}
# 金标准镜片 tail 映射（折射率已剥掉，low/去空格）
GOLD_LENS = {
    "ve84": "MR-8非", "v2topm": "MR-10非球", "om3p": "MR-8球Plus",
    "02tohm": "MR-10非球", "128非plm": "MR-8非", "ma73": "MR-7非",
    "v4ol": "uv400", "级8模p": "MR-8球模Plus", "18p": "MR-8非球Plus",
    "ma10": "MR-10非球", "m283duup": "MR-8球UVPlus", "m878": "MR-8球",
    "v8c60": "MR-8球60", "v8m": "MR-8", "v2—71": "MR-7非",
    "m球": "MR-8球", "m2838": "MR-8球",
}

# 整串（含折射率）精确命中表：仅这些逐字映射，不泛化
GOLD_WHOLE = {
    "16om3p": "1.6MR-8球Plus", "16702tohm": "1.67MR-10非球",
    "160128非plm": "1.60MR-8非", "16018p": "1.60MR-8非球Plus",
    "16m球": "1.60MR-8球",
}
# 面型词
FACE = {"非球面": "非球面", "球面": "球面", "非": "非球面", "球": "球面", "珠": "非球面"}
# UV 规整（用户：带数字的截止波长基本能判）
UV_CANON = {
    "uv400": "uv400", "v400": "uv400", "v4ol": "uv400", "w400": "uv400",
    "uv406": "uv406", "uv420": "uv420", "uv380": "uv380", "uv345": "uv345",
    "uv++": "UV++", "uvplus": "UV++", "w++": "UV++", "uv+": "UV++", "uv3g": "UV3G",
}


def _canon(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _lev(a, b):
    if a == b:
        return 0
    if not a or not b:
        return max(len(a), len(b))
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _best_membrane(s):
    """字母数字串 -> 膜系闭集里唯一最近候选，否则 None。"""
    c = _canon(s)
    if not c:
        return None
    if c in {_canon(v) for v in REQ_REAL}:
        return next(v for v in REQ_REAL if _canon(v) == c)
    # 子串吸附只对长度≥3 的串，避免单字符 '9' 命中 T90
    if len(c) >= 3:
        for v in sorted(REQ_REAL, key=len, reverse=True):
            if _canon(v) in c or c in _canon(v):
                return v
    # 编辑距离吸附排除单字母候选（P/HC 等短码靠精确匹配，不靠猜测吸附）
    scored = sorted((_lev(c, _canon(v)), v) for v in REQ_REAL
                    if len(_canon(v)) >= 4)
    if scored:
        d, v = scored[0]
        # 吸附门槛：短串差1、长串差≤2，且必须够长。避免 n/92/22/pzm 硬拽成膜系。
        tol = 1 if len(_canon(v)) <= 5 else 2
        if len(c) >= 4 and d <= tol and len([x for x in scored if x[0] == d]) == 1:
            return v
    return None


def norm_requirement(text):
    """加工要求 -> (规范值, 是否确定)。"""
    if not text:
        return None, False
    t = str(text).strip()
    low = t.lower()
    # 金标准精确命中（含中文前缀），最高优先
    for k, v in GOLD_REQ.items():
        if low == k or (_canon(t) and _canon(t) == _canon(k)):
            return v, True
    # 防雾膜 + 尾部膜系
    if "防" in t and ("雾" in t or "馏" in t or "消" in t or "细" in t):
        tail = re.sub(r"[^A-Za-z0-9\-]", "", low)
        m = _best_membrane(tail) if tail else None
        return ("防雾膜" + m) if m else "防雾膜", bool(m)
    # 蓝膜
    if "蓝" in t:
        tail = re.sub(r"[^A-Za-z0-9\-]", "", low)
        m = _best_membrane(tail)
        return ("蓝膜" + m) if m else "蓝SH", bool(m)
    # 特殊EMI
    if "特殊" in t or "特z" in low:
        return "特殊EMI", True
    m = _best_membrane(low)
    if m:
        return m, True
    return t, False


def _norm_refr(raw):
    """折射率：抓 1.xx，两位补 1.60/1.67 等，原样精度不动。"""
    s = raw.replace(" ", "")
    # 先试三位数字（1.499 特例）
    m3 = re.search(r"1[.,]?(\d{3})", s)
    if m3 and m3.group(1) == "499":
        return "1.499"
    # 两位数字：1.60/1.67/...，或 1.670/1.601 的第三位噪声
    m2 = re.search(r"1[.,]?(\d{2})", s)
    if m2:
        d = m2.group(1)
        if d in ("49", "56", "59", "60", "67", "74"):
            return "1." + d
    # 1.6 + 字母(om/ma/m)：1.6om-3P / 1.6m球 -> 1.60
    m1 = re.search(r"1[.,]?([oOmMaA])", s)
    if m1:
        return "1.60"
    return None


def norm_lens(text):
    """镜片种类 -> (折射率+材料/UV/面型, 是否确定)。折射率已很准，只吸附后段。"""
    if not text:
        return None, False
    t = str(text).strip()
    low = t.lower().replace(" ", "")
    # 整串精确命中（折射率紧贴噪声，仅这些逐字映射，不泛化）
    tc_all = _canon(t)
    for k, v in GOLD_WHOLE.items():
        if tc_all == _canon(k):
            return v, True
    refr = _norm_refr(low)
    # 先扫 UV：OCR 常把 uv400 读成 v4ol 混在材料串中间，先摘出来再加回
    uv_early = None
    for k, v in UV_CANON.items():
        if k in low or _canon(k) in _canon(low):
            uv_early = v
            break
    m = re.search(r"1[.,]?\d{2,3}", low)
    tail = low[m.end():] if m else low
    # 金标准整段 tail 命中
    tc = _canon(tail)
    for k, v in GOLD_LENS.items():
        if tc == _canon(k) or _canon(k) in tc:
            return (refr or "") + v + ((" " + uv_early) if uv_early and uv_early not in v else ""), True
    # 折射率后紧跟的噪声数字（如 1.60128非Plm 的 128）先剥掉
    tail2 = re.sub(r"^\d+", "", tail)
    for k, v in GOLD_LENS.items():
        if _canon(tail2) == _canon(k):
            return (refr or "") + v + ((" " + uv_early) if uv_early and uv_early not in v else ""), True
    # 闭集吸附：材料/UV/面型
    parts = []
    for v in sorted(MATERIAL | MODEL, key=len, reverse=True):
        if _canon(v) in _canon(tail2):
            parts.append(v)
    uv = None
    for k, v in UV_CANON.items():
        if k in tail2 or _canon(k) in _canon(tail2):
            uv = v
            break
    if uv:
        parts.append(uv)
    face = None
    for k, v in FACE.items():
        if k in t:
            face = v
            break
    if face:
        parts.append(face)
    if parts:
        return (refr or "") + "".join(dict.fromkeys(parts)), True
    return (refr or "") + tail if refr else t, False


def norm_order(text):
    """订单编号：占位符归一；其余原样（用户说无法确定只能翻产品册）。"""
    if not text:
        return None
    t = str(text).strip()
    if "返" in t:
        return "返工"
    # 保留前缀（如 VZ订单号），只有纯占位词才归一
    m = re.fullmatch(r"([A-Za-z0-9]+)?单[要子死灭字]*", t)
    if m:
        return (m.group(1) + "订单号") if m.group(1) else "订单号"
    if any(w in t for w in ("订单", "单子", "单要", "门单", "单字", "门羊", "羊子", "订单死", "单灭")):
        return "订单号"
    return t
