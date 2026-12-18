# -*- coding: utf-8 -*-
"""Step 4 —— 订单编号闭集吸附（只读策略）。

闭集来源：业务表 sheet27 B 列（真实订单号）+ owner 标注 + 1128 动态扩展。
规则（来自第二轮 field_strategy_comparison.csv）：
  - 距占位词（订单要/返工）更近时不吸附；仅当 OCR 像真实订单号（同时含字母+数字，
    长度>=5，或字母+连字符+数字）时启用。
  - 编辑距离<=1 且闭集命中恰好 1 个 → 自动采用（corrected_candidate）。
  - 命中 0 个 → unresolved/no_change；命中 >=2 个 → manual_review。
  - 原文 raw_ocr 逐字保留，不覆盖。

运行：venv python src/field_strategies/order_match.py
"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap       # noqa: E402
C = bootstrap()                          # 把 src/ 入 sys.path（独立运行与 notebook 均可）
from evaluation import edit_distance     # noqa: E402

_PLACEHOLDER_RE = re.compile(r"订单|返工|单[要子死灭字]|^[一—\-—\s]+$")


def looks_like_order(text):
    """是否像真实订单号（而非占位词）。"""
    t = str(text if text is not None else "").strip()
    if not t or _PLACEHOLDER_RE.search(t):
        return False
    has_letter = bool(re.search(r"[A-Za-z]", t))
    has_digit = bool(re.search(r"\d", t))
    return has_letter and has_digit and len(t) >= 5


def load_order_closed_set(truth=None, extra_orders=()):
    """从业务真值构建订单闭集。

    truth: {成品行:{字段:值}}；取「订单编号」字段中 looks_like_order 的值。
    extra_orders: 1128 新订单动态加载入口（owner/后续流程可传入新订单号）。
    返回排序后的去重列表（全集，供 1127 回归与 1128 候选共用）。
    """
    orders = set()
    if truth:
        for rec in truth.values():
            v = rec.get("订单编号")
            if looks_like_order(v):
                orders.add(str(v).strip())
    for o in extra_orders:
        if looks_like_order(o):
            orders.add(str(o).strip())
    return sorted(orders)


DEFAULT_CLOSED_SET = ["CI-148", "EW-480", "JOP2611039", "OPT-599"]


def match_order(value, raw_ocr=None, closed_set=None, nearest_placeholder=False):
    """订单闭集吸附。返回结构化 dict，不改原文。

    nearest_placeholder=True 时直接抑制（占位词旁不吸附）。
    """
    raw = raw_ocr if raw_ocr is not None else value
    cs = list(closed_set) if closed_set is not None else DEFAULT_CLOSED_SET
    out = {
        "raw_ocr": raw, "base": value, "candidates": [], "recommended": None,
        "status": "no_change", "rationale": "", "needs_review": False,
    }
    if not looks_like_order(raw) or nearest_placeholder:
        out["status"] = "no_change"
        out["rationale"] = "占位词/非订单号格式，抑制吸附" if nearest_placeholder else "非订单号格式，不吸附"
        return out

    hits = []
    for o in cs:
        if not looks_like_order(o):
            continue
        d = edit_distance(str(raw).strip(), o)
        if d <= 1:
            hits.append((d, o))
    hits.sort()
    out["candidates"] = [{"value": o, "edit_distance": d} for d, o in hits]
    if not hits:
        out["status"] = "unresolved"
        out["rationale"] = "闭集内无编辑距离<=1的候选"
        return out
    if len(hits) >= 2:
        out["status"] = "manual_review"
        out["rationale"] = "闭集命中%d个(<=1)，多候选进复核" % len(hits)
        out["needs_review"] = True
        return out
    # 恰好 1 个候选 → 自动采用
    d, o = hits[0]
    out["status"] = "corrected_candidate"
    out["recommended"] = o
    out["rationale"] = "闭集唯一候选 %s(编辑距离=%d)，自动采用" % (o, d)
    return out


def _demo():
    cs = DEFAULT_CLOSED_SET
    # 行11 J0P2611039 -> JOP2611039（0/O 形近，唯一候选）
    r11 = match_order("J0P2611039", raw_ocr="J0P2611039", closed_set=cs)
    assert r11["status"] == "corrected_candidate" and r11["recommended"] == "JOP2611039", r11
    # 行12 ZW-480 -> EW-480
    r12 = match_order("ZW-480", raw_ocr="ZW-480", closed_set=cs)
    assert r12["status"] == "corrected_candidate" and r12["recommended"] == "EW-480", r12
    # 行20 OPT-595 -> OPT-599
    r20 = match_order("OPT-595", raw_ocr="OPT-595", closed_set=cs)
    assert r20["status"] == "corrected_candidate" and r20["recommended"] == "OPT-599", r20
    # 行13 CI-148 精确命中闭集 → 原样（编辑距离0，推荐同值，视为 no change）
    r13 = match_order("CI-148", raw_ocr="CI-148", closed_set=cs)
    assert r13["recommended"] == "CI-148" and r13["status"] == "corrected_candidate", r13
    # 占位词抑制：14 格「订单号/订单要/返工」一律不吸附（误纠=0 的前提）
    for ph in ("订单号", "订单要", "返工", "VZ订单号", "门单要", "单"):
        rp = match_order(ph, raw_ocr=ph, closed_set=cs)
        assert rp["status"] == "no_change" and rp["recommended"] is None, (ph, rp)
    # nearest_placeholder 显式抑制
    rs = match_order("EW-480", raw_ocr="EW-480", closed_set=cs, nearest_placeholder=True)
    assert rs["status"] == "no_change"
    # 多候选进复核（人为构造双近邻闭集：EW-480 与 EF-480 距 "EX-480" 均为 1）
    rmulti = match_order("EX-480", raw_ocr="EX-480", closed_set=["EW-480", "EF-480", "ZZ-999"])
    assert rmulti["status"] == "manual_review" and rmulti["needs_review"] is True, rmulti
    # 动态加载：闭集来自 truth + 1128 新订单扩展
    tr = {11: {"订单编号": "JOP2611039"}, 12: {"订单编号": "EW-480"},
          13: {"订单编号": "CI-148"}, 20: {"订单编号": "OPT-599"},
          5: {"订单编号": "订单要"}, 21: {"订单编号": "返工"}}
    assert load_order_closed_set(tr) == DEFAULT_CLOSED_SET
    dyn = load_order_closed_set(tr, extra_orders=["NEW-777"])
    assert "NEW-777" in dyn
    print("order_match OK: 3 real orders matched uniquely, placeholders suppressed (0 false corrections), dynamic closed-set load works")


if __name__ == "__main__":
    __import__("sys").stdout.reconfigure(encoding="utf-8")
    _demo()
