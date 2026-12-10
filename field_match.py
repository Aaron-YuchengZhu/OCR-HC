# -*- coding: utf-8 -*-
"""手写三列的闭集匹配。

三列都不是自由文本，是闭集，只是粒度不同：

- **加工要求**：工人只写 9 种短形式（Pm/Ptm/PsM/PHC/HC/HCT/SH/SH-HT/P），
  外加中文前缀（蓝膜/淡蓝膜/防漏膜/防雾/防污膜/前蓝后绿）。
  从存货名称拉的 53 个长缩写（PSH-HT/EMI）**不是工人写的东西**，别拿它当词表。
- **镜片种类**：结构化语法 `折射率 + 面型/材料 + -数字 + 中文 + 后缀`，
  如 `1.60z-8珠`、`1.67z-10珠`、`1.499珠uv400`。折射率是 6 个值之一。
- **订单编号**：1764 个已知单号（从发货计划 9 张表拉）+ 占位符「订单号」。
  占位符占 37/111 行——工人写「订单号」表示「见订单」，不是要识别的内容。

实测命中率：加工要求 84%、折射率 85%、订单编号 37%。
订单编号低是手写拉丁字母在 20-30px 高时不可分辨，不是算法问题——
所以它必须配候选列表交人点选，不能自动填。
"""
import csv, os, re

ROOT = os.path.dirname(os.path.abspath(__file__))
XLSX = os.path.join(ROOT, "2026年12月份发货计划和生产12-4-1.xlsx")

# 工人实际写的 9 种加工要求短形式（目视联系表确认，不是从存货名推的）
REQ_LATIN = ["Pm", "Ptm", "PsM", "PHC", "HC", "HCT", "SH", "SH-HT", "P"]
REQ_ZH = ["蓝膜", "淡蓝膜", "防漏膜", "防雾", "防污膜", "前蓝后绿", "陶镜抗"]

# 手写体系统性混淆：0/O/D、1/I/l、2/Z、5/S、8/B、6/G、4/A
CONFUSE = {}
for grp, canon in (("0oq d", "0"), ("1il|", "1"), ("2z", "2"), ("5s", "5"),
                   ("8b", "8"), ("6g", "6"), ("4a", "4"), ("9", "9")):
    for ch in grp.replace(" ", ""):
        CONFUSE[ch] = canon

# 加工要求这一列只有字母（9 个词全字母），所以任何数字都是误读的字母。
# 实测最常见的：手写 m 是两座驼峰，被读成 22/21/2。
DIGIT_LETTER = {"2": "m", "4": "h", "9": "p", "0": "o", "1": "l",
                "5": "s", "6": "b", "8": "b", "3": "e", "7": "t"}

REFRACT = (1.499, 1.56, 1.59, 1.60, 1.67, 1.74)
# 显示用：1.60 不能写成 1.6，车间按这个对货
REFRACT_FMT = {1.499: "1.499", 1.56: "1.56", 1.59: "1.59",
               1.60: "1.60", 1.67: "1.67", 1.74: "1.74"}


def canon(s, numeric=False):
    """统一成小写字母数字。用于比较，不用于输出。

    `numeric=True` 才做手写混淆归并（0/O/D、2/Z、5/S…）。纯字母列（加工要求）
    必须关掉——否则 `s→5` 会把 `PES` 变成 `pe5`，跟 `P` 差 2 个编辑距离，
    本来该命中的反而匹配不上。
    """
    t = re.sub(r"[^a-z0-9]", "", (s or "").lower())
    return "".join(CONFUSE.get(c, c) for c in t) if numeric else t


def lev(a, b):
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


def _best(text, vocab, tol_ratio=0.34, numeric=False):
    """返回 [(距离, 候选)]，按距离升序。"""
    n = canon(text, numeric)
    if not n:
        return []
    return sorted((lev(n, canon(v, numeric)), v) for v in vocab)


def _accept(scored, tol_ratio=0.34):
    """距离在容差内才算命中；容差随候选长度缩放。

    两个字母的候选（Pm/PH/HC/SH）容差只能是 1，再宽就全是巧合。
    容差内出现多个候选时不猜，返回候选列表让人点——「PH」确实可能是
    Pm 也可能是 PHC，硬猜等于制造错误。
    """
    if not scored:
        return None, None, []
    d, v = scored[0]
    n = len(canon(v))
    tol = 1 if n <= 2 else max(1, int(n * tol_ratio))
    top = [(x, c) for x, c in scored if x <= tol]
    if not top:
        return None, None, [c for _, c in scored[:3]]
    if len(top) > 1 and top[0][0] == top[1][0]:
        return None, d, [c for _, c in top[:3]]   # 并列 → 交人
    return v, d, [c for _, c in top[:3]]


def match_requirement(text):
    """加工要求。返回 (值, 距离, 候选列表)。

    工人常在前面写数量（`13Ptm`、`2PHC`），先剥掉前导数字再匹配。
    再把剩余数字当误读的字母（`P22`→`Pm`、`Pm1`→`Pm`）——这一列 9 个词
    全是字母，数字只可能是误读。
    """
    t = re.sub(r"^\s*\d+(?=[A-Za-z])", "", text or "")
    v, d, cands = _accept(_best(t, REQ_LATIN))
    if v:
        return v, d, cands
    alt = "".join(DIGIT_LETTER.get(c, c) for c in t)
    if alt == t:                            # 没有数字，就别折叠字母：yy→y→P 是巧合
        alt = ""
    # 一个 m 常被拆成两座驼峰（P22→Pmm），把重复字母折叠回一个再试
    for cand in (alt, re.sub(r"(.)\1+", r"\1", alt)):
        if not cand or cand == t:
            continue
        v, d, cands = _accept(_best(cand, REQ_LATIN))
        if v:
            return v, d, cands
    for zh in REQ_ZH:                       # 中文前缀手写基本认不出，只做包含判断
        if zh in (text or ""):
            return zh, 0, [zh]
    return None, None, cands


def match_order(text, vocab):
    """订单编号。返回 (值, 距离, 候选列表)。

    占位符「订单号」/「单子」/「门羊子」这类要单独判——那是工人在说
    「见订单」，不是编号。
    """
    t = text or ""
    # 工人写「订单号」表示「见订单」，不是编号。手写被 OCR 读成各种形近字：
    # 订单子 / 订单要 / 门羊子 / 门单子 / Hkoi单子 / T00-单子。判据是「含单字」。
    if any(w in t for w in ("订单", "单子", "单要", "门单", "单字", "门羊", "羊子")):
        return "（见订单）", 0, []
    v, d, cands = _accept(_best(t, vocab, tol_ratio=0.25, numeric=True), tol_ratio=0.25)
    return v, d, cands


def match_lens(text):
    """镜片种类。返回 {字段: (值, 距离)}，只放匹配到的字段。

    折射率最可靠，先取；其余字段靠闭集吸附。
    """
    out = {}
    t = (text or "").lower().replace(" ", "")
    if not t:
        return out
    # 折射率：优先带小数点的，其次补回丢掉的小数点（168→1.68、1499→1.499）
    raw = None
    m = re.search(r"1[.,](\d{2,3})", t)
    if m:
        raw = float("1." + m.group(1))
    else:
        m = re.search(r"(?<!\d)(1499|1[4-7]\d{1,2})(?!\d)", t)
        if m:
            d = m.group()
            raw = float(d[:1] + "." + d[1:])
    if raw is not None:
        best = min(REFRACT, key=lambda r: abs(r - raw))
        # 差 0.02 以上说明读错了位数，仍然吸附但降低可信度
        out["折射率"] = (REFRACT_FMT[best], abs(best - raw))
    # 面型：工人写「非」「非球」「双非」「球」「球模」，不是「非球面」全称。
    # 「珠」是「非」的 OCR 误读（用户确认 `1.499珠uv400` 实为 `1.499非uv400`），
    # 同样按非球处理。顺序：双非 > 非/珠 > 球，别让「非球」里的「球」抢先。
    # 「非UVPLUS」里非和 UV 是同一行的两个字段，都要提。
    if "双非" in t:
        out["面型"] = ("双非", 0)
    elif "非" in t or "珠" in t:
        out["面型"] = ("非球面", 0)
    elif "球" in t:                       # 「球」「球模」都算球面
        out["面型"] = ("球面", 0)
    # 只认带型号的 UV，光秃秃的「uv」当没写——工人几乎每行都写 uv，
    # 匹配出来只是噪声，还让「折射率 1.6 / UV UV」这种傻显示出现
    for name, keys in (("UVPLUS", ("uvplus", "uv+")),
                       ("UV++", ("uv++", "w++")),
                       ("UV400", ("uv400", "w400")),
                       ("UV420", ("uv420",)), ("UV406", ("uv406",)),
                       ("UV380", ("uv380",))):
        if any(k in t for k in keys):
            out["UV"] = (name, 0)
            break
    return out


def load_order_vocab(path=XLSX):
    """从发货计划 9 张明细表拉已知客户订单号。读不到返回空集。"""
    try:
        from openpyxl import load_workbook
    except ImportError:
        return set()
    if not os.path.exists(path):
        return set()
    wb = load_workbook(path, read_only=True, data_only=True)
    out = set()
    for nm in ("国际未完成", "国内未完成", "国际已完成", "国内已完成",
               "国际包装已换好", "国内包装已换好", "本月国际发货",
               "本月国内发货", "暂停订单"):
        if nm not in wb.sheetnames:
            continue
        for row in wb[nm].iter_rows(min_row=3, max_col=3, values_only=True):
            v = row[2] if len(row) > 2 else None
            if v and isinstance(v, str) and v.strip():
                out.add(v.strip())
    wb.close()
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


def selftest():
    """用实测样例验匹配。全部来自 42 张照片的真实读数。"""
    # 加工要求：实测 OCR 读数 → 应吸附到工人真写的短形式
    for raw, want in (("pyc", "PHC"), ("psy", "PsM"), ("HC", "HC"),
                      ("SH-HT", "SH-HT"), ("Psm", "PsM"), ("SM-HT", "SH-HT"),
                      ("Ptm", "Ptm"), ("Pm", "Pm"), ("HCt", "HCT")):
        got, d, _ = match_requirement(raw)
        assert got == want, (raw, got, want)

    # 两字母并列时必须交人，不能猜：PH 既像 Pm 也像 P；PES 只差 P 一个编辑距离
    for raw in ("PH", "PES", "by", "is", "yy", "zn"):
        got, d, cands = match_requirement(raw)
        assert got is None and cands, (raw, got, cands)

    # 手写 m 是两座驼峰，常被读成 22/21 —— 这一列没有数字，数字必是误读
    for raw in ("P22", "P21", "Pm1", "13Ptm"):
        got, d, _ = match_requirement(raw)
        assert got in ("Pm", "Ptm"), (raw, got)

    # 订单编号：占位符不能被当成编号
    assert match_order("订单子", set())[0] == "（见订单）"
    assert match_order("门羊子", set())[0] == "（见订单）"
    # 精确命中
    voc = {"Rico-080", "TOO-041", "WZ2-050"}
    assert match_order("Rico-080", voc)[0] == "Rico-080"
    # 系统性混淆能救回来：w22 → WZ2（2/Z 混淆），但仍要给出候选
    v, d, cands = match_order("w22-050", voc)
    assert v == "WZ2-050" and cands, (v, d, cands)

    # 镜片种类：折射率补小数点，且 1.60 不能显示成 1.6
    assert match_lens("1.60z-8珠")["折射率"][0] == "1.60"
    assert match_lens("168")["折射率"][0] == "1.67"
    assert match_lens("1.499珠uv400")["UV"][0] == "UV400"
    assert match_lens("1.672-10112m")["折射率"][0] == "1.67"
    # 光秃秃的 uv 不产生字段，免得显示「UV UV」
    assert "UV" not in match_lens("1.6uv")
    # 「珠」是「非」的误读，按非球；「球」「球模」按球面；「非UVPLUS」两字段都提
    assert match_lens("1.499珠uv400")["面型"][0] == "非球面"
    assert match_lens("1.60球模")["面型"][0] == "球面"
    d = match_lens("1.60非UVPLUS")
    assert d["面型"][0] == "非球面" and d["UV"][0] == "UVPLUS", d
    assert match_lens("1.60双非")["面型"][0] == "双非"
    # 前导数量要剥掉
    assert match_requirement("13Ptm")[0] == "Ptm"

    # 表头四字段
    h = match_header("加硬生产记录表 班组：Z 班次：夜 记录人：邵侠3强 日期：11.29")
    assert h["班组"] == ("Z", 1.0) and h["班次"] == ("夜", 1.0), h
    assert h["日期"] == ("11.29", 1.0) and h["记录人"][0] == "邵侠3强", h
    h = match_header("班组：F 班次：60 记录人：位 日期：11.30")
    assert h["班次"][1] < 0.5 and h["记录人"][1] < 0.5, h
    print("field_match selftest OK")


if __name__ == "__main__":
    selftest()
