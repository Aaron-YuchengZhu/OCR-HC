"""识别区域规则与列级语法（识别设置 / 识别规则设置）。

业务事实：
- 业务人员会在表格下方/部门空白区域写大大的统计信息，不按表格行列填写；
- 一旦某一行的「订单编号（编号）」与「镜片种类（品名）」同时为空，
  该行及后续横行的数据都不再属于表格正文，应停止识别；
- 列级语法：加工要求＝英文字母＋连字符＋偶发颜色词；数量/等级列＝整数或 x.5，`-` 表示空值。

规则持久化在 SQLite `recognition_settings` 表，识别端与 WebUI 共用。
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
SETTINGS_TABLE = "recognition_settings"
SETTINGS_KEY = "rules"

# 颜色/膜色词（按长词优先剥离）：手写在缩写前后加的涂膜标注，如 蓝膜PSH / PSHHT 防滑膜
DEFAULT_COLOR_WORDS: list[str] = [
    "淘镜抗红外膜", "前蓝后绿", "防雾膜", "防滑膜", "黄绿膜", "蓝膜", "防雾",
    "特殊", "蓝", "兰", "凸", "凹",
]

# 膜层/颜色描述允许的汉字（2026-12-28 补充：作业员除单字颜色外还会写膜层描述，如 凸蓝膜、蓝膜P、前蓝后绿）
DEFAULT_COATING_CHARS: str = "蓝绿黄红紫灰橙棕茶粉黑金白青彩透明亮暗哑前后上下左右内外凸凹双单向渐层色膜防雾滑反光抗红外变"

DEFAULT_RULES: dict = {
    "stop_on_empty_anchor": True,
    "anchor_fields": ["订单编号", "镜片种类"],
    "anchor_empty_tokens": ["", "-", "--", "—", "－", "一", "na", "null", "none", "空", "/"],
    "scope": "row_and_below",
    "min_empty_run": 2,
    "large_statistics_guard": True,
    "column_grammars": {
        "加工要求": {
            "kind": "letters_hyphen_optional_color",
            "allowed_pattern": r"^[A-Za-z—\-\s/]+$",
            "occasional_color_words": list(DEFAULT_COLOR_WORDS),
            "coating_chars": list(DEFAULT_COATING_CHARS),
            "digit_policy": "flag_for_review",
        },
        "number": {
            "kind": "integer_or_half",
            "allowed_pattern": r"^(?:[0-9]+(?:\.5)?|-)$",
            "empty_token": "-",
        },
    },
}


def ensure_table(con: sqlite3.Connection) -> None:
    con.execute(
        f"""CREATE TABLE IF NOT EXISTS {SETTINGS_TABLE} (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )


def _now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def get_rules(con: sqlite3.Connection) -> dict:
    ensure_table(con)
    row = con.execute(f"SELECT value_json FROM {SETTINGS_TABLE} WHERE key=?", (SETTINGS_KEY,)).fetchone()
    if row is None:
        return json.loads(json.dumps(DEFAULT_RULES))
    try:
        saved = json.loads(row[0])
    except (TypeError, ValueError):
        return json.loads(json.dumps(DEFAULT_RULES))
    merged = json.loads(json.dumps(DEFAULT_RULES))
    merged.update({k: v for k, v in saved.items() if k != "column_grammars"})
    if isinstance(saved.get("column_grammars"), dict):
        merged["column_grammars"].update(saved["column_grammars"])
    return merged


def save_rules(con: sqlite3.Connection, rules: dict) -> dict:
    ensure_table(con)
    merged = get_rules(con)
    for key in ("stop_on_empty_anchor", "anchor_fields", "anchor_empty_tokens",
                "scope", "min_empty_run", "large_statistics_guard", "column_grammars"):
        if key in rules:
            merged[key] = rules[key]
    con.execute(
        f"""INSERT INTO {SETTINGS_TABLE}(key, value_json, updated_at) VALUES(?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
        (SETTINGS_KEY, json.dumps(merged, ensure_ascii=False), _now()),
    )
    return merged


def _is_empty_anchor(value, empty_tokens: set[str]) -> bool:
    return str(value if value is not None else "").strip().lower() in empty_tokens


def _header_rows(by_row: dict[int, dict[str, str]]) -> set[int]:
    """表头行：行内多个格子的值就是字段名本身（如 加工要求=「加工要求」、B=「B」）。

    表头行没有编号/品名锚点，若不先排除，锚点规则会把整张表判成表外。
    """
    out: set[int] = set()
    for gr, row in by_row.items():
        if not row:
            continue
        hits = 0
        for field, val in row.items():
            v = str(val or "").strip().replace(" ", "")
            if v and v == str(field).strip().replace(" ", ""):
                hits += 1
        if hits >= 2 and hits >= 0.3 * len(row):
            out.add(gr)
    return out


def compute_out_of_scope_rows(records: list[dict], rules: dict | None = None) -> dict[int, str]:
    """按 grid_row 顺序扫描：锚点字段（编号+品名）同时为空的行及其后所有行停止识别。

    records: 至少含 grid_row, field_name, raw_ocr/final_value 的字典列表。
    返回 {grid_row: reason}，仅包含被规则判为正文之外的行。

    - 表头行（值为字段名本身）不参与判定，也不会被标成表外；
    - 批次里根本没有锚点字段时不做任何判定（避免把整批取消）；
    - scope=row_only 只标当前行，不连带后续行。
    """
    rules = rules or DEFAULT_RULES
    if not rules.get("stop_on_empty_anchor", True):
        return {}
    empty_tokens = {str(t).strip().lower() for t in rules.get("anchor_empty_tokens", DEFAULT_RULES["anchor_empty_tokens"])}
    anchor_fields = [str(f) for f in rules.get("anchor_fields", DEFAULT_RULES["anchor_fields"])]
    all_fields = {str(r.get("field_name") or "") for r in records}
    anchors = [f for f in anchor_fields if f in all_fields]
    if not anchors:
        return {}

    by_row: dict[int, dict[str, str]] = {}
    for r in records:
        gr = int(r.get("grid_row") or 0)
        field = str(r.get("field_name") or "")
        val = r.get("final_value")
        if val is None or str(val).strip() == "":
            val = r.get("raw_ocr")
        by_row.setdefault(gr, {})[field] = str(val if val is not None else "")

    header = _header_rows(by_row)
    scope = str(rules.get("scope") or "row_and_below")
    min_run = max(1, int(rules.get("min_empty_run", DEFAULT_RULES.get("min_empty_run", 2)) or 1))
    out: dict[int, str] = {}

    # 逐行把锚点状态分类：filled / empty / no_anchor（该行没这几个字段，视作空白段的延续）
    ordered = [gr for gr in sorted(by_row) if gr not in header]
    states: list[tuple[int, str]] = []
    for gr in ordered:
        row = by_row[gr]
        present = [f for f in anchors if f in row]
        if not present:
            states.append((gr, "no_anchor"))
        elif all(_is_empty_anchor(row.get(f, ""), empty_tokens) for f in present):
            states.append((gr, "empty"))
        else:
            states.append((gr, "filled"))

    # 连续 ≥ min_run 行的锚点同时为空才认定为表尾统计区（单行空白常是表格分段/空行，不误杀）
    i = 0
    first_block_end = None
    while i < len(states):
        if states[i][1] != "empty":
            i += 1
            continue
        j = i
        while j < len(states) and states[j][1] in ("empty", "no_anchor"):
            j += 1
        block = states[i:j]
        if len(block) >= min_run:
            for g, s in block:
                if s == "empty":
                    out[g] = "编号与品名同时为空：疑似表尾大字统计，停止识别"
                else:
                    out[g] = "后续横行：编号与品名已空，停止识别"
            first_block_end = j
            break
        i = j

    if first_block_end is not None and scope != "row_only":
        for g, s in states[first_block_end:]:
            out.setdefault(g, "后续横行：编号与品名已空，停止识别")
    return out


def validate_column_value(field_name: str, field_type: str, value, rules: dict | None = None) -> str | None:
    """列级语法校验：返回违规原因或 None。用于复核端标红与候选引导。"""
    rules = rules or DEFAULT_RULES
    v = str(value if value is not None else "").strip()
    if not v or v.lower() in {str(t).strip().lower() for t in rules.get("anchor_empty_tokens", [])}:
        return None
    grammars = rules.get("column_grammars", {})
    if field_name == "加工要求":
        g = grammars.get("加工要求", DEFAULT_RULES["column_grammars"]["加工要求"])
        if re.search(r"\d", v):
            return f"加工要求「{v}」含数字，是 OCR 歧义字形；请对照原图改成英文字母缩写"
        color_words = sorted(g.get("occasional_color_words", DEFAULT_COLOR_WORDS), key=len, reverse=True)
        rest = v
        for w in color_words:
            rest = rest.replace(w, "")
        rest = re.sub(r"\s+", "", rest)
        if rest == "" and v.strip() != "":
            return None  # 纯颜色/膜色描述（如「防雾膜」「凸蓝膜」）
        ref = set(g.get("coating_chars") or DEFAULT_COATING_CHARS)
        cn = "".join(ch for ch in rest if "\u4e00" <= ch <= "\u9fff")
        letters = "".join(ch for ch in rest if not ("\u4e00" <= ch <= "\u9fff"))
        if cn and any(ch not in ref for ch in cn):
            return "加工要求只允许英文字母、连字符与颜色/膜层描述（如 蓝膜、凸蓝膜、前蓝后绿、防滑膜），不支持其他汉字"
        if letters and not re.fullmatch(g["allowed_pattern"], letters):
            return "加工要求只允许英文字母、连字符与颜色/膜层描述（如 蓝膜、凸蓝膜、前蓝后绿、防滑膜），不支持其他字符"
        if letters or cn:
            return None
        return "加工要求只允许英文字母、连字符与颜色/膜层描述（如 蓝膜、凸蓝膜、前蓝后绿、防滑膜）"
    if field_type == "number":
        g = grammars.get("number", DEFAULT_RULES["column_grammars"]["number"])
        if re.fullmatch(g["allowed_pattern"], v):
            return None
        # 数字A/数字B 形式（126/7.5，手写小数点可被 OCR 读成 '-'）：
        # 两侧均为合法数值即放行；统计口径 A+B 在识别端 parse_number 生效，
        # 标注按原文保留（126/7-5）。含 '/' 但不是合法 A/B 形式直接拒绝，
        # 不落入单簇兜底（如 "126/" 是残缺 A/B，不应按 "126" 放行）
        if "/" in v:
            sides = v.replace("，", ".").replace("。", ".").split("/")
            if len(sides) == 2:
                total = 0.0
                ok = True
                for s in sides:
                    s = re.sub(r"(?<=\d)-(?=\d)", ".", s.strip())
                    if not re.fullmatch(r"\d+(?:\.\d+)?", s):
                        ok = False
                        break
                    total += float(s)
                if ok and 0 <= total <= 20000:
                    return None
            return "数量列只允许整数或 x.5，'-' 表示空值"
        # 备注噪声兜底：数字格带手写备注（粘：3 / 破92），全文恰好一个合法
        # 数字簇（整数或 x.5，≤20000）时放行——与识别端 parse_number 兜底同口径
        clusters = re.findall(r"\d+(?:\.\d+)?", v.replace("，", ".").replace("。", "."))
        if len(clusters) == 1:
            f = float(clusters[0])
            if 0 <= f <= 20000 and (f == int(f) or f * 2 == int(f * 2)):
                return None
        return "数量列只允许整数或 x.5，'-' 表示空值"
    return None


def apply_to_batch(con: sqlite3.Connection, batch_id: str, rules: dict | None = None) -> dict:
    """把区域规则应用到指定批次的 pending 记录：标记 business_rule_flags 并取消正文外记录。

    只处理 pending 记录，不触碰已人工核对过的真值；追加 cancelled 事件留痕。
    """
    rules = rules or get_rules(con)
    rows = con.execute(
        "SELECT record_id, grid_row, field_name, raw_ocr, final_value, business_rule_flags, review_status "
        "FROM review_records WHERE batch_id=? ORDER BY grid_row, grid_col, field_name",
        (batch_id,),
    ).fetchall()
    out_rows = compute_out_of_scope_rows([dict(r) for r in rows], rules)
    auto_cancel = bool(rules.get("large_statistics_guard", True))
    changed = 0
    for r in rows:
        gr = int(r["grid_row"])
        reason = out_rows.get(gr)
        if not reason or r["review_status"] != "pending":
            continue
        try:
            flags = json.loads(r["business_rule_flags"] or "[]")
        except (TypeError, ValueError):
            flags = []
        if not isinstance(flags, list):
            flags = []
        mark = "outside_recognition_scope"
        if mark not in flags:
            flags.append(mark)
        con.execute(
            "UPDATE review_records SET business_rule_flags=?, review_status=? WHERE record_id=?",
            (json.dumps(flags, ensure_ascii=False), "cancelled" if auto_cancel else "pending", r["record_id"]),
        )
        if auto_cancel:
            con.execute(
                "INSERT INTO review_events(record_id, event_type, payload, actor, at) VALUES(?, 'cancelled', ?, ?, ?)",
                (r["record_id"],
                 json.dumps({"reason": reason, "rule": "stop_on_empty_anchor", "batch_id": batch_id}, ensure_ascii=False),
                 "recognition_rules", _now()),
            )
        changed += 1
    return {"batch_id": batch_id, "out_of_scope_rows": len(out_rows), "flagged_records": changed,
            "cancelled_records": changed if auto_cancel else 0, "reasons": out_rows}
