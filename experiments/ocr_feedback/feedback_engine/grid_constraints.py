"""日报表拆格约束：识别表头行/废行，避免把印刷表头或噪声当成数据格。

背景
----
旧批次（recognize.py 加表头约束之前提取）里，表头带会被当成 grid_row=1 拆出
20 个「废格」；「重拆此格」只重算 bbox，并不重新判定该行是否为表头，所以点多少次
都无效。本模块提供与 production/recognize.py 的 dr_extract 同源的行级约束，
供复核期清理与重拆校验使用。
"""

from __future__ import annotations

import re
from collections import defaultdict

# 印刷表头常见词：即使 OCR 把长列名截断成单字/词组，也会命中这些词
HEADER_WORDS = (
    "镀膜工号", "工号", "炉号", "订单编号", "镜片种类", "加工要求",
    "检验数量", "检验结果", "检验", "报废", "加硬", "清洗面型", "面型",
    "亮点", "镀膜", "颜色不良", "点子", "垃圾", "其它", "返工",
)

# 数据行有效信号列（与 recognize._daily_row_signal_ok 一致）
SIGNAL_FIELDS = ("订单编号", "镜片种类", "加工要求")
NOISE_RE = re.compile(r"[\s_\-—.。,，、/\\|:：;；一]+")


def _clean(text: object) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def header_hits(records: list[dict]) -> int:
    """统计一行中 OCR 文本命中表头字段名/关键词的格数。"""
    hits = 0
    for rec in records:
        text = _clean(rec.get("raw_ocr"))
        field = _clean(rec.get("field_name"))
        if not text:
            continue
        if len(text) >= 2 and field and (field.startswith(text) or text.startswith(field)):
            hits += 1
        elif any(w in text for w in HEADER_WORDS):
            hits += 1
    return hits


def is_header_row(records: list[dict]) -> bool:
    """与 recognize.dr_extract 同源：任意列文本是字段名的前缀/全等，或命中表头词，≥3 格即表头行。"""
    return header_hits(records) >= 3


def is_junk_row(records: list[dict]) -> bool:
    """非表头行中，有效信号不足且无数字格 → 噪声/废行。"""
    sig = "".join(str((rec.get("raw_ocr") or "")) for rec in records
                  if rec.get("field_name") in SIGNAL_FIELDS)
    sig = NOISE_RE.sub("", sig)
    if len(sig) >= 4:
        return False
    has_number = any(
        re.search(r"\d", str(rec.get("raw_ocr") or ""))
        for rec in records
        if rec.get("field_type") != "text"
    )
    return not has_number


def classify_rows(records: list[dict], *, kind: str = "daily") -> dict[tuple[str, int], tuple[str, str]]:
    """按 (image_path, grid_row) 分组，返回 {key: (label, reason)}。

    label ∈ {"header", "junk", "valid"}；hard 表与 summary 不做日报表行级清理。
    """
    if kind != "daily":
        return {}
    groups: dict[tuple[str, int], list[dict]] = defaultdict(list)
    for rec in records:
        key = (str(rec.get("image_path") or ""), int(rec.get("grid_row") or 0))
        groups[key].append(rec)
    out: dict[tuple[str, int], tuple[str, str]] = {}
    for key, group in groups.items():
        hits = header_hits(group)
        if is_header_row(group):
            out[key] = ("header", f"表头行（命中 {hits}/{len(group)} 格）")
        elif is_junk_row(group):
            out[key] = ("junk", "废行（有效字符信号不足且无数字）")
        else:
            out[key] = ("valid", "")
    return out
