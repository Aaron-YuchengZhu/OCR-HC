# -*- coding: utf-8 -*-
"""检验日报表新规则：只抓真正影响产量的字段，种类名称不再精确转录。

纯函数、零依赖（不加载 OCR），可单独 `python day_rules.py` 跑断言自检。

新规则要点（用户 2026-12-10 明确）：
- 检验工号 = 数字+字母；数字是检验工代号（不重要），末尾字母是加硬班组代号（重要，单独成列）。
- 检验数量：整数后的「两点/三点水」样符号一律 = 0.5；一个点+数字按小数原样读准。
- 种类名称要求大幅下降：只分 1.499/1.50 与 MR7/8 两类，不再全量精确转录镜片/膜系名。
- 直径默认 75，其它（65/70）写在订单编号/镜片种类末尾且不明显。
- 排序：镀膜班组 → 机号（数值升序，可跳号） → 工号（字母或字母+数字）。
"""

import re

# 整数后表示 0.5 的手写/OCR 形态：两个及以上点、三点水(氵)、片假名シ、全角冒号、
# 单个尾点（OCR 常把「两点」读成一句点）。注意「.5」已经写全的小数不受影响。
_HALF_TAIL = re.compile(r"(?<=\d)(?:\.{2,}|氵|シ|：|;|；|。)\s*$")
_ONE_TAIL = re.compile(r"(?<=\d)\.\s*$")


def normalize_half_symbol(s):
    """把 0.5 的手写符号归一成 `.5`，供 parse_number 前置调用。"""
    if not s:
        return s
    t = str(s).strip()
    t = _HALF_TAIL.sub(".5", t)
    t = _ONE_TAIL.sub(".5", t)
    return t


_NUM_CLUSTER = re.compile(r"\d+(?:\.\d+)?")
_AB_SPLIT = re.compile(r"[/∕]")
_DASH_DEC = re.compile(r"(?<=\d)-(?=\d)")


def _ab_side_value(side, cap=20000):
    """A/B 形式单侧的数值解析：O→0、l/I→1、手写小数点被 OCR 读成 '-' 等。"""
    s = str(side or "").strip()
    if not s:
        return None
    s = normalize_half_symbol(s)
    s = s.replace("，", ".").replace("。", ".").replace("·", ".")
    s = s.replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1")
    s = _DASH_DEC.sub(".", s)  # 7-5 → 7.5
    if not re.fullmatch(r"[-+]?\d+(?:\.\d+)?", s):
        return None
    v = float(s)
    return v if 0 <= v <= cap else None


def parse_ab_sum(t, cap=20000):
    r"""「数字A/数字B」形式（如 126/7.5，OCR 常读作 126/7-5）：统计口径 = A+B。

    标注仍按原文（复核值/rec_gt 保留 126/7-5），和只在识别端 num 及
    后续统计/交付层消费。两侧都能解析成合法数值才返回和，否则 None
    （交人工/VLM），不给单侧瞎猜。
    """
    parts = _AB_SPLIT.split(str(t or "").strip())
    if len(parts) != 2:
        return None
    a = _ab_side_value(parts[0], cap)
    b = _ab_side_value(parts[1], cap)
    if a is None or b is None:
        return None
    s = a + b
    return s if 0 <= s <= cap else None


def extract_remark_number(t, cap=20000):
    r"""备注+数字兜底：数字格 OCR 常带手写备注（如 `粘：3`、`破92`），只认数字不认备注。

    仅当全文恰好一个数字簇、且是合法整数或 x.5、不超单格上限才提取；
    多簇（`粘：3补:5`）歧义不猜，返回 None 交人工/VLM。
    """
    clusters = _NUM_CLUSTER.findall(str(t or ""))
    if len(clusters) != 1:
        return None
    v = float(clusters[0])
    if not (0 <= v <= cap):
        return None
    if v != int(v) and v * 2 != int(v * 2):
        return None
    return v


def parse_qty(s):
    """检验数量/通用数字解析：0.5 符号 + 逗号千位/小数歧义，按 0.5 倍数判定。

    与 recognize.parse_number 同语义，单独放这里供无 OCR 依赖的测试直接跑。
    """
    if not s:
        return None
    t = normalize_half_symbol(s)
    t = t.replace(" ", "").replace("，", ",").replace("·", ".")
    t = t.replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1")
    if "/" in t:
        s2 = parse_ab_sum(t)  # 数字A/数字B → A+B（标注保留原文）
        if s2 is not None:
            return s2
    if "," not in t:
        if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", t):
            return float(t)
        return extract_remark_number(t)  # 备注噪声兜底（粘：3 → 3）
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+", t):
        return float(t.replace(",", ""))
    opts = []
    for cand in (t.replace(",", "."), t.replace(",", "")):
        if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", cand):
            v = float(cand)
            opts.append((abs(v * 2 - round(v * 2)) < 1e-9, v))
    half = [v for ok, v in opts if ok]
    if len(half) == 1:
        return half[0]
    if len(half) == 2:
        return opts[0][1]
    return opts[0][1] if opts else None


def split_worker_cell(text):
    """从合并的工号格拆出 (镀膜工号, 检验工代号, 加硬班组字母)。

    合并格形如 `A1  35B` / `B 12A` / `35B`：
    - 镀膜工号 = 开头字母(+可选数字)，如 A / B / A1 / B1。
    - 检验工号 = 数字+字母；数字(检验工代号)不重要，末尾字母=加硬班组，必须单列。
    只有一个字母没数字时无法判定，班组留空、不猜。
    """
    toks = str(text or "").upper().split()
    if not toks:
        return "", "", ""
    head = toks[0]                       # 镀膜工号在第一个 token
    gm = re.match(r"^([A-Z]\d*)", head)
    gonghao = gm.group(1) if gm else ""
    # 检验工号从第二个 token 起：数字是检验工代号，末尾字母是加硬班组。
    # 只有一个字母没数字时无法判定，班组留空、不猜。
    code = team = ""
    for tok in toks[1:] + ([toks[0]] if len(toks) == 1 and not gm else []):
        im = re.fullmatch(r"(\d+)([A-Z])", tok)
        if im:
            code, team = im.group(1), im.group(2)
            break
    return gonghao, code, team


def classify_material(*texts):
    """种类名称降维：只判 1.499/1.50 还是 MR7/8，其余一律不追。"""
    joined = "".join(str(t or "") for t in texts).replace(" ", "").lower()
    if re.search(r"1[.:,]\s*499|1[.:,]\s*50|1[.:,]\s*5(?![0-9])", joined):
        return "1.499/1.50"
    if re.search(r"mr\s*-?\s*[78]", joined) or re.search(r"(?<![a-z])[78](?![0-9])", joined):
        return "MR7/8"
    return None


def parse_diameter(*texts):
    r"""直径只在原文标注时才写 ￠ 值；默认 75 不写（原表即留空）。

    M0：原表 75 是默认值、通常不写；电子表识别到直径标注才写 `￠60/￠65/￠70/￠75`，
    没标注就留空，不给每行硬塞 ￠75。
    item59: 裸两位直径扩到含 60；`[^\d.]` 排除 `1.60` 这类折射率小数冒充直径。
    """
    joined = " ".join(str(t or "") for t in texts if t)
    # 直径符号变体：希腊字母 φ/Φ/ϕ、⌀、∅、ø/Ø、￠ 统一都算直径标注（WebUI 侧归一成 Ø）
    m = re.search(r"[￠φΦϕ⌀∅øØ直径]\s*(60|65|70|75)", joined)
    if not m:
        m = re.search(r"(?:^|[^\d.])(60|65|70|75)\s*$", joined)
    return "￠%s" % m.group(1) if m else None


FURNACE_SEP_RE = re.compile(r"[、,，.．\s]+")
FURNACE_CHARS_RE = re.compile(r"[0-9、,，.．\s]+")
FURNACE_TOKEN_RE = re.compile(r"[0-9]{1,2}")


def parse_furnace_value(value):
    """镀膜日报表炉号口径（用户 2026-12-31 确认）：`无` 或 1~4 个 1~20 的整数，以 `、` 分隔。

    手写小顿号常被 OCR 读成 `.` / `,` / 空格，故分隔符全部兼容并归一成 `、`；
    单个炉号超过 20（如 27/107/127）或超过 4 个一律判不合规，返回 None。
    注意：V1.0 聚合表沿用旧 split_furnace（1~30、连写按位拆），互不影响。
    """
    s = str(value if value is not None else "").strip()
    if not s:
        return None
    if s == "无":
        return "无"
    if not FURNACE_CHARS_RE.fullmatch(s):
        return None
    parts = [p for p in FURNACE_SEP_RE.split(s) if p]
    if not 1 <= len(parts) <= 4:
        return None
    nums = []
    for p in parts:
        if not FURNACE_TOKEN_RE.fullmatch(p):
            return None
        n = int(p)
        if not 1 <= n <= 20:
            return None
        nums.append(str(n))
    return "、".join(nums)


def split_furnace(text):
    """V1.0 炉号拆分（旧聚合表专用）：点写/连写多炉号 → [炉号...]，范围 1~30，>30 判异常返回 []。

    镀膜日报表新口径见 parse_furnace_value（`、` 分隔、单炉 ≤20、最多 4 个、允许 `无`）。
    V1.0 举例：`2.3`、`213` 均解析为 `2`、`3`。规则：
    - 1~2 位数字且值在 1~30：单个炉号（如 `12`=12号机，不拆成 1、2）；
    - ≥3 位连写：中间的 `1` 视为连笔分隔噪声（`213`→`23`→2、3），按位拆成个位数炉号；
    - 单炉号超范围（31~99 / 0）：判异常返回 []。
    ponytail: 中间 1 去噪是针对 V1.0 举例的启发式；若真实炉号连写被误拆，
    改为显式分隔符解析即可。
    """
    s = str(text or "").strip()
    if not s:
        return []
    nums = []
    for part in re.split(r"[^0-9]+", s):
        if not part:
            continue
        v = int(part)
        if len(part) <= 2:
            if 1 <= v <= 30:
                nums.append(v)
            else:
                return []  # 单炉号超范围/0：识别异常
            continue
        # ≥3 位连写：去中间的 1（连笔噪声），按位拆
        clean = part[0] + part[-1] if "1" in part[1:-1] else part
        for ch in clean:
            d = int(ch)
            if not 1 <= d <= 9:
                return []
            nums.append(d)
    return nums


def worker_sort_key(gonghao):
    m = re.match(r"([A-Za-z]+)(\d*)", str(gonghao or ""))
    if not m:
        return (99, 99)
    return (ord(m.group(1)[0].upper()) - ord("A"), int(m.group(2)) if m.group(2) else 0)


def row_sort_key(grp, machine, gonghao):
    """班组 → 机号(数值升序) → 工号(字母序, 同字母按数字)。"""
    mn = re.search(r"\d+", str(machine or ""))
    return (str(grp or ""), int(mn.group()) if mn else 999, worker_sort_key(gonghao))


def derive_row(cells):
    """从一行 cells 提取新规则要求逐行记录的派生字段。"""
    raw_worker = (cells.get("镀膜工号", {}) or {}).get("text") or ""
    gonghao, code, team = split_worker_cell(raw_worker)
    order = (cells.get("订单编号", {}) or {}).get("text") or ""
    lens = (cells.get("镜片种类", {}) or {}).get("text") or ""
    return {
        "镀膜工号": gonghao,
        "检验工代号": code,
        "加硬班组": team,
        "材料分类": classify_material(order, lens),
        "直径": parse_diameter(order, lens),
    }


def _assert():
    # 0.5 符号
    assert parse_qty("267") == 267
    assert parse_qty("267..") == 267.5
    assert parse_qty("267...") == 267.5
    assert parse_qty("267氵") == 267.5
    assert parse_qty("267。") == 267.5
    assert parse_qty("267.5") == 267.5
    assert parse_qty("1,340") == 1340
    assert parse_qty("13,40") == 1340
    # 工号拆分
    assert split_worker_cell("A1  35B") == ("A1", "35", "B")
    assert split_worker_cell("B 12A") == ("B", "12", "A")
    assert split_worker_cell("A") == ("A", "", "")
    assert split_worker_cell("35B") == ("", "35", "B")
    # 材料二分类
    assert classify_material("1.499 球", "") == "1.499/1.50"
    assert classify_material("1.50 非球", "") == "1.499/1.50"
    assert classify_material("MR-8", "") == "MR7/8"
    assert classify_material("", "MR7 UV") == "MR7/8"
    assert classify_material("EW-480", "球") is None
    # 直径：识别到才写带符号值，默认留空（M0）
    assert parse_diameter("EW-480", "1.499 ￠65") == "￠65"
    assert parse_diameter("EW-480", "球") is None
    assert parse_diameter("", "1.50 70") == "￠70"
    assert parse_diameter("订单子", "1.60v-8c60") == "￠60"   # item59: 行16 真直径
    assert parse_diameter("返2", "1.60") is None             # 折射率 1.60 不冒充 ￠60
    # 排序：班组→机号(跳号升序)→工号
    rows = [("A", "12机", "A1"), ("A", "3机", "A2"), ("A", "3机", "A1"), ("B", "1机", "B1")]
    got = sorted(rows, key=lambda r: row_sort_key(*r))
    assert got == [("A", "3机", "A1"), ("A", "3机", "A2"), ("A", "12机", "A1"), ("B", "1机", "B1")]
    # V1.0 炉号拆分
    assert split_furnace("2.3") == [2, 3]
    assert split_furnace("213") == [2, 3]
    assert split_furnace("12") == [12]          # 2位合法炉号不拆
    assert split_furnace("5") == [5]
    assert split_furnace("31") == []            # >30 异常
    assert split_furnace("0") == []
    assert split_furnace("2,3") == [2, 3]
    # 镀膜日报表炉号新口径
    assert parse_furnace_value("7、8") == "7、8"
    assert parse_furnace_value("2、5、11、20") == "2、5、11、20"
    assert parse_furnace_value("8.7") == "8、7"          # 顿号被 OCR 读成点
    assert parse_furnace_value("无") == "无"
    assert parse_furnace_value("21") is None             # 单炉 >20
    assert parse_furnace_value("107") is None
    assert parse_furnace_value("2、3、4、5、6") is None   # 超过 4 个
    assert parse_furnace_value("9F") is None
    assert parse_furnace_value("0") is None
    print("day_rules 自检通过 (36 项)")


if __name__ == "__main__":
    _assert()
