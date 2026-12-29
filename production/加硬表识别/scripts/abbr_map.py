# -*- coding: utf-8 -*-
"""领域缩写规范化：把 OCR 乱读的字母数字串吸附到真实闭集。

映射数据外置在 data/领域映射表.csv（类别/OCR串/规范值/来源/依据），本模块只加载，
不硬编码大字典。闭集来自 data/加工名称缩写.csv（发货计划存货名切的 6 类缩写）。

原则（用户明确）：
1. 折射率不动（已很准）；1.6 这种两位补成 1.60。
2. 膜系/材料/UV/偏光：有闭集依据或金标准映射的替换，推断不出原样返回 + 标 uncertain。
3. 产品/客户代号（PLUS/M2/RW/HK...）无法确定，原样保留。
"""
import re, csv, os, sys
ROOT = os.path.join(getattr(sys, "_MEIPASS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")), "data")


def _read_csv(name):
    """读 data/ 下的 csv；缺文件或缺列都明确报错，绝不静默返回空表。"""
    path = os.path.join(ROOT, name)
    try:
        with open(path, encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            fields = set(reader.fieldnames or [])
            return list(reader), fields
    except FileNotFoundError:
        raise FileNotFoundError(
            "[abbr_map] 映射文件缺失：%s（exe 打包请把 data/%s 一起打进去）" % (path, name))
    except Exception as e:
        raise RuntimeError("[abbr_map] 读取映射文件失败：%s：%s" % (path, e)) from e


# ---- 缩写闭集 ----
_rows, _fields = _read_csv("加工名称缩写.csv")
if not {"缩写", "类别"} <= _fields:
    raise RuntimeError("[abbr_map] 加工名称缩写.csv 缺列（需要 缩写/类别），实际：%s" % sorted(_fields))
CAT = {}
for _r in _rows:
    _a = _r["缩写"].strip()
    if _a:
        CAT.setdefault(_r["类别"].strip(), set()).add(_a)
MEMBRANE = CAT.get("镀膜膜系", set())
UVSET = CAT.get("UV截止", set())
MATERIAL = CAT.get("单体材料", set())
MODEL = CAT.get("型号代号", set())

# ---- 领域映射表（外置，可增量维护）----
_rows, _fields = _read_csv("领域映射表.csv")
if not {"类别", "OCR串", "规范值", "来源", "依据"} <= _fields:
    raise RuntimeError(
        "[abbr_map] 领域映射表.csv 缺列（需要 类别/OCR串/规范值/来源/依据），实际：%s" % sorted(_fields))
DOMAIN = {}
for _r in _rows:
    _c, _k, _v = _r["类别"].strip(), _r["OCR串"].strip(), _r["规范值"].strip()
    if _c and _k and _v:
        DOMAIN.setdefault(_c, {})[_k.lower()] = _v

# 大小写不敏感规范值归一（用户 2026-12-28：PLUS==Plus、UV==uv）：同一规范值只保留首次出现的写法
_CANON_SEEN = {}
for _c in list(DOMAIN):
    for _k, _v in list(DOMAIN[_c].items()):
        _key = _v.lower()
        if _key not in _CANON_SEEN:
            _CANON_SEEN[_key] = _v
        elif _CANON_SEEN[_key] != _v:
            DOMAIN[_c][_k] = _CANON_SEEN[_key]

_CAT_REQ = ("加工要求映射", "加工要求映射（新增·高频错例）")
_CAT_LENS_TAIL = ("镜片尾映射",)
_CAT_WHOLE = ("镜片整串映射", "镜片种类整串映射（新增·高频错例）")
_CAT_UV = ("UV规整",)
_CAT_REQ_EXTRA = ("加工要求闭集补充",)

# 缺关键类别直接报错：宁可停，也不静默退化成空映射
for _c in _CAT_REQ + _CAT_LENS_TAIL + _CAT_WHOLE + _CAT_UV + _CAT_REQ_EXTRA:
    if not DOMAIN.get(_c):
        raise RuntimeError(
            "[abbr_map] 领域映射表.csv 类别为空或缺失：%s（data/领域映射表.csv 被改动？）" % _c)

GOLD_REQ = {}
for _c in _CAT_REQ:
    GOLD_REQ.update(DOMAIN[_c])
GOLD_LENS = dict(DOMAIN[_CAT_LENS_TAIL[0]])
GOLD_WHOLE = {}
for _c in _CAT_WHOLE:
    GOLD_WHOLE.update(DOMAIN[_c])
UV_CANON = dict(DOMAIN[_CAT_UV[0]])
# 真实加工要求闭集 = 发货计划膜系 + 映射表里的闭集补充；不收录"防漏膜"（不在闭集，是编辑距离编造）
REQ_REAL = sorted(MEMBRANE | set(DOMAIN[_CAT_REQ_EXTRA[0]].values()))
# 组合闭集参考（折射率/材料/面型/膜系/UV）只作依据，不参与逐串映射。

# 面型词（极短兜底，未纳入外置表）
FACE = {"非球面": "非球面", "球面": "球面", "非": "非球面", "球": "球面", "珠": "非球面"}


def _canon(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _canon_cn(s):
    """保留中文的规范形式：镜片串里的 球/非/模 不能像字母那样被删掉。"""
    return re.sub(r"[^a-z0-9+\u4e00-\u9fff]", "", (s or "").lower())


_WHOLE_KEYS = {_canon_cn(k): v for k, v in GOLD_WHOLE.items()}
_WHOLE_VALUES = sorted(set(GOLD_WHOLE.values()), key=len, reverse=True)
_LENS_KEYS = {_canon_cn(k): v for k, v in GOLD_LENS.items()}
_LENS_VALUES = sorted(set(GOLD_LENS.values()), key=len, reverse=True)
_LENS_VALUE_KEYS = {_canon_cn(v): v for v in _LENS_VALUES}
_UV_VALUES = {_canon_cn(v): v for v in UV_CANON.values()}
_WHOLE_NOISE_RE = re.compile(r"^1[.,]?(\d{2})(\d)(.*)$")
_CLEAN_MAT = ("mr-7", "mr-8", "mr-10", "mr7", "mr8", "mr10", "pc", "tac", "asa", "blokz", "boost", "kp", "mr74")


def _clean_lens(t, low):
    """输入本身已是规范镜片串（如 1.60MR-8非UV++PLUS）时不再拆词重排。"""
    if not re.match(r"^1[.,]?\d{2,3}", low):
        return False
    body = re.sub(r"^1[.,]?\d{2,3}", "", low)
    if body in _CLEAN_MAT:
        return True
    return any(body.startswith(m) for m in _CLEAN_MAT) and ("球" in t or "非" in t or "珠" in t)


def _append_uv(v, uv):
    if uv and "uv" not in v.lower():
        return " " + uv
    return ""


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
    # 精确命中（含中文前缀、高频错例新增表），最高优先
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
    # 已是规范整串：原样返回，保证规范化幂等
    tc_whole = _canon_cn(t)
    for v in _WHOLE_VALUES:
        if tc_whole == _canon_cn(v):
            return v, True
    # 整串精确命中（折射率紧贴噪声，逐字映射，不泛化）
    if tc_whole in _WHOLE_KEYS:
        return _WHOLE_KEYS[tc_whole], True
    if _clean_lens(t, low):
        return t, True
    # 折射率后多读一位的受控兜底：1.672-10 -> 1.67-10，仍只认映射表里已有的键
    mn = _WHOLE_NOISE_RE.match(low)
    if mn:
        cand = "1." + mn.group(1) + mn.group(3)
        if _canon_cn(cand) in _WHOLE_KEYS:
            return _WHOLE_KEYS[_canon_cn(cand)], True
    refr = _norm_refr(low)
    # 先扫 UV：OCR 常把 uv400 读成 v4ol 混在材料串中间，先摘出来再加回
    uv_early = None
    for k, v in UV_CANON.items():
        if k in low or _canon_cn(k) in _canon_cn(low):
            uv_early = v
            break
    m = re.search(r"1[.,]?\d{2,3}", low)
    tail = low[m.end():] if m else low
    # 金标准整段 tail 命中（先精确，再允许映射表里的子串，避免 m球 误配 MR-8）
    tc = _canon_cn(tail)
    if tc in _LENS_KEYS:
        v = _LENS_KEYS[tc]
        return (refr or "") + v + _append_uv(v, uv_early), True
    if tc in _LENS_VALUE_KEYS:
        v = _LENS_VALUE_KEYS[tc]
        return (refr or "") + v + _append_uv(v, uv_early), True
    for k, v in GOLD_LENS.items():
        ck = _canon_cn(k)
        if len(ck) >= 2 and ck in tc:
            return (refr or "") + v + _append_uv(v, uv_early), True
    # 规范尾串 + UV/型号后缀（如 1.67MR-7非 uv400、1.60MR-8球UV++）
    for v in _LENS_VALUES:
        vl = v.lower()
        if tail.startswith(vl):
            rest = tail[len(vl):]
            uv = _UV_VALUES.get(_canon_cn(rest)) if rest else None
            if not rest or uv:
                return (refr or "") + v + ((" " + uv) if uv else ""), True
    # 折射率后紧跟的噪声数字（如 1.60128非Plm 的 128）先剥掉
    tail2 = re.sub(r"^\d+", "", tail)
    if _canon_cn(tail2) in _LENS_KEYS:
        v = _LENS_KEYS[_canon_cn(tail2)]
        return (refr or "") + v + _append_uv(v, uv_early), True
    if _canon_cn(tail2) in _LENS_VALUE_KEYS:
        v = _LENS_VALUE_KEYS[_canon_cn(tail2)]
        return (refr or "") + v + _append_uv(v, uv_early), True
    for k, v in GOLD_LENS.items():
        if _canon_cn(tail2) == _canon_cn(k):
            return (refr or "") + v + _append_uv(v, uv_early), True
    # 闭集吸附：材料/UV/面型
    parts = []
    for v in sorted(MATERIAL | MODEL, key=len, reverse=True):
        if _canon_cn(v) in _canon_cn(tail2):
            parts.append(v)
    uv = None
    for k, v in UV_CANON.items():
        if k in tail2 or _canon_cn(k) in _canon_cn(tail2):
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
