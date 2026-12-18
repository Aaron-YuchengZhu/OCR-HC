# -*- coding: utf-8 -*-
"""Step 2 —— 数量字段候选推断（只读策略，绝不覆盖 raw_ocr / 生产值）。

三条规则（来自第二轮 field_strategy_comparison.csv 与 item 59 校准）：
  1. 多视图候选保留：把 6 视图里读到的所有不同数字都作为候选 + 票数（行7 163.5 在票池里）。
  2. 孤立 0 / 小数点 .5：整数串里一个 `0` 可能是误识的小数点、另一个 `0` 是孤立噪声，
     枚举「删一个 0 再插 .」/「0 当小数点」/「尾数前插 .」并按列量级排序（行6 7005→70.5）。
  3. 不覆盖原文：输出里 raw_ocr 逐字保留，候选单独列，recommended 恒为 None（只产候选待复核）。

本模块不依赖真值、不依赖生产脚本，纯字符串/数值推导。
"""
import re

_NUM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")


def parse_numeric(text):
    """从视图文本里提取纯数字（含小数点）；带千分位/前后噪声返回 None。"""
    if text is None:
        return None
    m = _NUM_RE.match(str(text))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _view_texts(views):
    """兼容两种视图结构：dict{name:str|{text}} 或 list[{view,text,conf}]。"""
    if not views:
        return []
    if isinstance(views, dict):
        vals = []
        for k in sorted(views):
            v = views[k]
            vals.append(v.get("text") if isinstance(v, dict) else v)
        return vals
    if isinstance(views, list):
        return [v.get("text") for v in views if isinstance(v, dict)]
    return []


def _fmt(value):
    """数字转候选字符串：整数不带 .0，一位小数保留。"""
    if value is None:
        return None
    return ("%g" % float(value))


def _integer_edit_candidates(raw_digits):
    """对无小数点的数字串枚举孤立 0 / .5 改写，返回 {候选字符串: 规则}。"""
    out = {}
    s = raw_digits
    zeros = [i for i, c in enumerate(s) if c == "0"]
    trailing = s[-1] if s else ""
    # 规则：尾数前插小数点（.5 规则，末位为非零数字时才像小数）
    if len(s) >= 2 and trailing in "123456789":
        out[s[:-1] + "." + trailing] = "dot_before_last"
    # 规则：删一个孤立 0 再套 .5（7005 -> 705 -> 70.5）
    for i in zeros:
        t = s[:i] + s[i + 1:]
        if len(t) >= 2 and t[-1] in "123456789":
            out[t[:-1] + "." + t[-1]] = "isolated_zero_dot5"
    # 规则：某个 0 本身就是误识的小数点（7005 -> 7.005 / 70.05）
    for i in zeros:
        out[s[:i] + "." + s[i + 1:]] = "zero_as_dot"
    return out


def _decimals(text):
    return len(text.split(".")[1]) if "." in text else 0


def _rank(candidates, view_values, refs):
    """启发式排序：视图票 > 孤立0规则 > 列小数位一致 > 列量级内。

    ponytail: 纯启发式打分，列量级用 [0.1*min, 10*max] 宽松包围；若误纠上升，
    改为按 owner 逐列标注的合法值闭集过滤（见 dispatcher）。
    """
    pos_refs = [abs(r) for r in refs if r is not None]
    lo = min(pos_refs) * 0.1 if pos_refs else 0.0
    hi = max(pos_refs) * 10 if pos_refs else float("inf")
    ref_decs = [_decimals(_fmt(r)) for r in refs if r is not None]
    one_dec_support = any(d >= 1 for d in ref_decs)

    def score(item):
        sc = 0
        v = item["value"]
        if v in view_values:
            sc += 3
        if item["rule"] == "isolated_zero_dot5":
            sc += 2
        elif item["rule"] == "zero_as_dot":
            sc += 1
        if one_dec_support and _decimals(_fmt(v)) == 1:
            sc += 1
        if lo <= abs(v) <= hi:
            sc += 1
        return sc

    for c in candidates:
        c["score"] = score(c)
    candidates.sort(key=lambda c: (-c["score"], c["value"]))
    return candidates


def infer_quantity(value, raw_ocr=None, views=None, reference_values=None):
    """产出数量候选。**不修改 value / raw_ocr**。

    返回 dict:
      base        生产数值（原样）
      raw_ocr     原始 OCR 字符串（逐字保留）
      view_votes  [{value,votes,sources}] 多视图原样票（含 base）
      candidates  [{value,rule,rationale,score}] 合并排序后的候选（不含 base）
      recommended恒为 None（本轮只产候选，交 dispatcher/owner 决定）
      needs_review  True 当存在与 base 不同的候选
    """
    base = value
    raw = raw_ocr if raw_ocr is not None else _fmt(value)
    texts = _view_texts(views)
    parsed = [parse_numeric(t) for t in texts]
    parsed = [p for p in parsed if p is not None]

    votes = {}
    for t, p in zip(texts, parsed):
        if p is None:
            continue
        key = _fmt(p)
        votes.setdefault(key, {"value": p, "votes": 0, "sources": []})
        votes[key]["votes"] += 1
        votes[key]["sources"].append(t)
    view_votes = sorted(votes.values(), key=lambda x: (-x["votes"], x["value"]))

    candidates = []
    seen = set()
    base_fmt = _fmt(base)

    # 1) 多视图候选保留：视图里出现、且与 base 不同的值
    for vote in view_votes:
        key = _fmt(vote["value"])
        if key == base_fmt or key in seen:
            continue
        seen.add(key)
        candidates.append({
            "value": vote["value"], "rule": "multi_view",
            "rationale": "%d/%d 视图读到此值" % (vote["votes"], len(texts)),
        })

    # 2) 孤立 0 / .5 规则：仅对无小数点的整数串触发
    raw_digits = str(raw).strip()
    if base is not None and "." not in raw_digits and raw_digits.isdigit():
        for text, rule in _integer_edit_candidates(raw_digits).items():
            try:
                v = float(text)
            except ValueError:
                continue
            key = _fmt(v)
            if key == base_fmt or key in seen:
                continue
            seen.add(key)
            candidates.append({
                "value": v, "rule": rule,
                "rationale": "整数 %s 经 %s 改写为 %s" % (raw_digits, rule, text),
            })

    refs = list(reference_values or [])
    view_values = {v["value"] for v in view_votes}
    candidates = _rank(candidates, view_values, refs)

    return {
        "base": base,
        "raw_ocr": raw,
        "view_votes": view_votes,
        "candidates": candidates,
        "recommended": None,           # 只产候选，不自动采用
        "needs_review": bool(candidates),
    }


def _demo():
    # 行6：7005 —— 孤立0/.5 规则必须产出 70.5，且不碰 raw/base
    v6 = {"view_0": "7005", "view_1": "7005", "view_2": "27005",
          "tight_view_0": "7OD5", "tight_view_1": "7OD5", "tight_view_2": "7005"}
    r6 = infer_quantity(7005.0, raw_ocr="7005", views=v6,
                        reference_values=[82, 16.5, 6, 64, 487, 1425, 47.5, 135.5, 965.5])
    vals6 = [c["value"] for c in r6["candidates"]]
    assert 70.5 in vals6, r6
    assert r6["raw_ocr"] == "7005" and r6["base"] == 7005.0
    assert r6["recommended"] is None and r6["needs_review"] is True
    top6 = [c for c in r6["candidates"] if c["value"] == 70.5][0]
    # 70.5 可经「0 当小数点」或「删孤立0再套.5」两条规则得到，二者都是文档化路径
    assert top6["rule"] in ("zero_as_dot", "isolated_zero_dot5") and top6["score"] >= 3, top6

    # 行7：16.5 —— 多视图候选 163.5 必须保留（2/6 票），不覆盖 base
    v7 = {"view_0": "16.5", "view_1": "16.5", "view_2": "163.5",
          "tight_view_0": "16.5", "tight_view_1": "16.5", "tight_view_2": "163.5"}
    r7 = infer_quantity(16.5, raw_ocr="16.5", views=v7,
                        reference_values=[82, 7005, 6, 47.5, 135.5])
    c163 = [c for c in r7["candidates"] if c["value"] == 163.5]
    assert c163 and c163[0]["rule"] == "multi_view", r7
    assert "2/6 视图" in c163[0]["rationale"], c163
    assert r7["base"] == 16.5 and r7["raw_ocr"] == "16.5"
    assert r7["recommended"] is None

    # 干净值：47.5 —— 无候选、无需复核（不制造噪音）
    r47 = infer_quantity(47.5, raw_ocr="47.5",
                         views={"view_0": "47.5", "view_1": "47.5", "view_2": "47.5"})
    assert r47["candidates"] == [] and r47["needs_review"] is False, r47

    # 1128 结构：list 形态 views 也能读
    r1128 = infer_quantity(None, raw_ocr="163.5",
                           views=[{"view": "view_0", "text": "163.5"},
                                  {"view": "view_1", "text": "16.5"}])
    assert any(c["value"] == 16.5 for c in r1128["view_votes"]), r1128

    print("quantity_inference OK: 行6 7005->70.5候选; 行7 163.5 2/6票候选; 原文/base 未覆盖")


if __name__ == "__main__":
    _demo()
