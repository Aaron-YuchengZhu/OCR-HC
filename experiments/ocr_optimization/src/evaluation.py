# -*- coding: utf-8 -*-
"""与两套真值对照算 准确率 / CER / 整行完全正确率（strict + norm 各一套）。

重要（2026-12-14 修正）：`norm` 之前只是对 golden.json 自己的文本做去连字符，
与 strict 完全相同（99/102），是「假的第二套指标」。现已改为：
- strict：vs `data/golden.json` 的 expect，逐字相等（= recognize.py --selftest 口径）。
- norm：vs `golden/11月加硬生产记录表.xlsx` sheet27 E 组块（业务真值），
  比较前仅做「去连字符 + 去空格 + 大小写归一」，不做语义替换/同义词合并。

业务真值加载见 `business_truth.py`；本模块只依赖传入的 truth dict。
另外提供三方对照分类：占位符等价 / 口径分歧 / 真错（golden.json 自身漏纠或识别错）。
"""
import re

# 向后兼容：保留本模块的 norm_compare（与 business_truth 同定义）
def norm_compare(s):
    """仅去连字符 + 去空格 + 小写；不 NFKC、不做语义替换。"""
    return re.sub(r"[-\s]", "", str(s if s is not None else "")).lower()


def cell_hit(value, golden, is_num=False, mode="strict"):
    """strict 对 golden.json 的单元格命中判定。mode 保留以兼容旧调用。"""
    if golden is None:
        return None
    if is_num:
        try:
            return value is not None and abs(float(value) - float(golden)) < 0.01
        except (TypeError, ValueError):
            return False
    if mode == "norm":
        return norm_compare(value) == norm_compare(golden)
    return str(value if value is not None else "") == str(golden)


def edit_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def business_cell_hit(records, truth, text_fields):
    """norm：逐格对业务真值判定（延迟 import 避免循环）。"""
    from business_truth import business_hit, norm_compare as _norm
    total = hit = cer_dist = cer_len = 0
    per_field, row_status, detail = {}, {}, []
    for r in records:
        field, row = r["field"], r.get("成品行")
        val = r.get("final")
        t = truth.get(row, {}).get(field) if row else None
        h = business_hit(val, truth.get(row, {}), field) if t is not None else None
        if field in text_fields and t is not None:
            cer_dist += edit_distance(norm_compare(val), norm_compare(t))
            cer_len += len(norm_compare(t))
        if h is not None:
            total += 1
            pf = per_field.setdefault(field, {"total": 0, "hit": 0})
            pf["total"] += 1
            if h:
                hit += 1
                pf["hit"] += 1
            if row:
                st = row_status.setdefault(row, {"total": 0, "hit": 0})
                st["total"] += 1
                st["hit"] += int(bool(h))
        detail.append({"row": row, "field": field, "final": val, "business": t, "hit": h})
    full_rows = sum(1 for st in row_status.values() if st["total"] and st["hit"] == st["total"])
    return dict(total=total, hit=hit,
                accuracy=round(hit / total, 4) if total else 0.0,
                cer_dist=cer_dist, cer_len=cer_len,
                cer=round(cer_dist / cer_len, 4) if cer_len else 0.0,
                rows=len(row_status), full_rows=full_rows,
                full_row_rate=round(full_rows / len(row_status), 4) if row_status else 0.0,
                per_field={k: {**v, "accuracy": round(v["hit"] / v["total"], 4) if v["total"] else 0.0}
                           for k, v in per_field.items()}), row_status, detail


def classify_business_misses(records, truth, text_fields=("订单编号", "镜片种类", "加工要求")):
    """把对业务真值的 miss 分成 占位符等价 / 口径分歧 / 真错 三类。

    - 占位符等价：双方都是「订单号/订单要」类占位（业务表无实际订单号）。
    - 真错：数字列相对偏差 >10%（小数点错位如 7005 vs 70.5），
      或文本列 golden.json 真值与业务真值归一相等但 OCR 错了。
    - 其余：规范值口径分歧（golden.json 与业务表写法不同，如 PSH-HT vs PSHHT）。
    """
    from business_truth import business_hit, norm_compare as _norm
    counts = {"placeholder": 0, "caliber_diff": 0, "real_error": 0}
    items = {"placeholder": [], "caliber_diff": [], "real_error": []}
    for r in records:
        field, row = r["field"], r.get("成品行")
        val, g = r.get("final"), r.get("golden")
        t = truth.get(row, {}).get(field) if row else None
        if t is None or business_hit(val, truth.get(row, {}), field) is not False:
            continue
        rec = {"row": row, "field": field, "final": val, "business": t, "golden": g}
        if (re.search(r"订单(号|要)", str(val)) and re.search(r"订单(号|要)", str(t))):
            kind = "placeholder"
        elif field not in text_fields:
            try:
                rel = abs(float(val) - float(t)) / max(abs(float(t)), 1e-9)
            except (TypeError, ValueError):
                rel = 0.0
            kind = "real_error" if rel > 0.1 else "caliber_diff"
        elif norm_compare(g) == norm_compare(t):
            kind = "real_error"      # golden 与业务一致，OCR 错
        else:
            kind = "caliber_diff"
        counts[kind] += 1
        items[kind].append(rec)
    return counts, items


def _measure_strict(records, text_fields):
    """strict：对 golden.json 逐字（保持原算法不动）。"""
    total = hit = cer_dist = cer_len = 0
    per_field, row_status = {}, {}
    for r in records:
        g, field = r.get("golden"), r["field"]
        is_num = field not in text_fields
        h = cell_hit(r.get("final"), g, is_num=is_num, mode="strict")
        if field in text_fields and g not in (None, ""):
            cer_dist += edit_distance(str(r.get("final") or ""), str(g))
            cer_len += len(str(g))
        pf = per_field.setdefault(field, {"total": 0, "hit": 0})
        if h is not None:
            total += 1
            pf["total"] += 1
            if h:
                hit += 1
                pf["hit"] += 1
        row = r.get("成品行")
        if row and h is not None:
            st = row_status.setdefault(row, {"total": 0, "hit": 0})
            st["total"] += 1
            st["hit"] += int(bool(h))
    full_rows = sum(1 for st in row_status.values() if st["total"] and st["hit"] == st["total"])
    return dict(total=total, hit=hit,
                accuracy=round(hit / total, 4) if total else 0.0,
                cer_dist=cer_dist, cer_len=cer_len,
                cer=round(cer_dist / cer_len, 4) if cer_len else 0.0,
                rows=len(row_status), full_rows=full_rows,
                full_row_rate=round(full_rows / len(row_status), 4) if row_status else 0.0,
                per_field={k: {**v, "accuracy": round(v["hit"] / v["total"], 4) if v["total"] else 0.0}
                           for k, v in per_field.items()}), row_status


def evaluate(records, text_fields=("订单编号", "镜片种类", "加工要求"), business_truth=None):
    """返回 (metrics, row_status_strict)。

    metrics 顶层保持 strict 口径（向后兼容），另加：
      metrics['strict']      —— 对 golden.json 逐字
      metrics['norm']        —— 对 business_truth(sheet27) 归一
      metrics['norm_detail'] —— norm 逐格三方对照
      metrics['classification'] —— miss 三分类
    """
    strict, row_status = _measure_strict(records, text_fields)
    metrics = dict(strict)
    metrics["strict"] = strict
    if business_truth is not None:
        norm, norm_rows, norm_detail = business_cell_hit(records, business_truth, text_fields)
        metrics["norm"] = norm
        metrics["norm_detail"] = norm_detail
        counts, items = classify_business_misses(records, business_truth, text_fields)
        metrics["classification"] = {"counts": counts, "items": items}
        metrics["norm_accuracy"] = norm["accuracy"]
        metrics["norm_cer"] = norm["cer"]
        metrics["norm_full_row_rate"] = norm["full_row_rate"]
    return metrics, row_status


def _demo():
    recs = [
        {"field": "订单编号", "final": "订单号", "golden": "订单号", "成品行": 5},
        {"field": "镜片种类", "final": "1.60MR-8", "golden": "1.60MR-8非", "成品行": 5},
        {"field": "加工要求", "final": "PSHHT", "golden": "PSH-HT", "成品行": 5},
    ]
    truth = {5: {"订单编号": "订单要", "镜片种类": "1.60MR-8非", "加工要求": "PSHHT"}}
    m, _ = evaluate(recs, business_truth=truth)
    s, n = m["strict"], m["norm"]
    assert s["hit"] == 1, s                 # strict: 仅订单号逐字命中
    assert n["hit"] == 1, n                 # norm: 仅加工要求 PSHHT==PSHHT
    assert n["total"] == 3
    assert m["classification"]["counts"]["placeholder"] == 1   # 订单号/订单要 占位符等价
    assert m["classification"]["counts"]["real_error"] == 1    # 镜片 golden==业务但 OCR 漏字
    print("evaluation dual-truth OK: strict=%.4f norm=%.4f miss=%s" %
          (s["accuracy"], n["accuracy"], m["classification"]["counts"]))


if __name__ == "__main__":
    _demo()
