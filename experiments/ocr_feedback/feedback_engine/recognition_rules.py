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


FURNACE_MAX_COUNT = 4
FURNACE_MAX_NUM = 20
_FURNACE_SEP_RE = re.compile(r"[、,，.．\s]+")
_FURNACE_CHARS_RE = re.compile(r"[0-9、,，.．\s]+")
_FURNACE_TOKEN_RE = re.compile(r"[0-9]{1,2}")


def parse_furnace_value(value) -> str | None:
    """校验并归一炉号：`无` 或 1~4 个 1~20 的整数，以 `、` 分隔。

    手写顿号常被 OCR 读成点/逗号/空格，兼容并归一成 `、`；
    与生产端 production/加硬表识别/scripts/day_rules.py:parse_furnace_value 同口径。
    """
    s = str(value if value is not None else "").strip()
    if not s:
        return None
    if s == "无":
        return "无"
    if not _FURNACE_CHARS_RE.fullmatch(s):
        return None
    parts = [p for p in _FURNACE_SEP_RE.split(s) if p]
    if not 1 <= len(parts) <= FURNACE_MAX_COUNT:
        return None
    nums = []
    for p in parts:
        if not _FURNACE_TOKEN_RE.fullmatch(p):
            return None
        n = int(p)
        if not 1 <= n <= FURNACE_MAX_NUM:
            return None
        nums.append(str(n))
    return "、".join(nums)


def validate_column_value(field_name: str, field_type: str, value, rules: dict | None = None) -> str | None:
    """列级语法校验：返回违规原因或 None。用于复核端标红与候选引导。"""
    rules = rules or DEFAULT_RULES
    v = str(value if value is not None else "").strip()
    if not v or v.lower() in {str(t).strip().lower() for t in rules.get("anchor_empty_tokens", [])}:
        return None
    if field_name == "炉号":
        return None if parse_furnace_value(v) is not None else (
            f"炉号可为 1~{FURNACE_MAX_NUM} 的数字，最多 {FURNACE_MAX_COUNT} 个，用「、」分隔，或填「无」：{v!r}"
        )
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
        "SELECT record_id, image_path, grid_row, field_name, raw_ocr, final_value, business_rule_flags, review_status "
        "FROM review_records WHERE batch_id=? ORDER BY grid_row, grid_col, field_name",
        (batch_id,),
    ).fetchall()
    recs = [dict(r) for r in rows]
    out_rows = compute_out_of_scope_rows([dict(r) for r in recs], rules)
    tail_rows = compute_tail_span_stats_rows(recs)
    auto_cancel = bool(rules.get("large_statistics_guard", True))
    changed = 0
    for r in recs:
        gr = int(r["grid_row"])
        reason = out_rows.get(gr)
        rule = "stop_on_empty_anchor"
        tail_key = (str(r.get("image_path") or ""), gr)
        if not reason and tail_key in tail_rows:
            reason = tail_rows[tail_key]
            rule = "tail_span_stats"
        if not reason or r["review_status"] != "pending":
            continue
        try:
            flags = json.loads(r["business_rule_flags"] or "[]")
        except (TypeError, ValueError):
            flags = []
        if not isinstance(flags, list):
            flags = []
        mark = "outside_recognition_scope" if rule == "stop_on_empty_anchor" else "tail_span_stats"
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
                 json.dumps({"reason": reason, "rule": rule, "batch_id": batch_id}, ensure_ascii=False),
                 "recognition_rules", _now()),
            )
        changed += 1
    return {"batch_id": batch_id, "out_of_scope_rows": len(out_rows), "tail_span_rows": len(tail_rows),
            "flagged_records": changed,
            "cancelled_records": changed if auto_cancel else 0, "reasons": out_rows}


# ---- 表尾跨格整表统计（用户 2026-12-31 约定）----
# 操作人员在表尾用大字跨格写整表统计（如「7缸/58.5」），笔画跨多个格子：
# 前两列（镀膜工号/炉号）全空、检验数量无有效数字、且位于最后一个填了工号/炉号
# 的数据行之后。这类内容不识别，按空值（NA 等价）处理。
_TAIL_EMPTY_VALUES = {"", "_", "-", "--", "—", "－", "一", "/", "//", "\\",
                      "／", "＼", "空", "na", "null", "none", "。", "."}
_TAIL_NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")
_TAIL_ANCHOR_FIELDS = ("镀膜工号", "炉号")
_TAIL_QTY_FIELD = "检验数量"


def _tail_cell_empty(rec: dict) -> bool:
    for key in ("final_value", "raw_ocr"):
        v = str(rec.get(key) or "").strip().lower()
        if v not in _TAIL_EMPTY_VALUES:
            return False
    return True


def compute_tail_span_stats_rows(records: list[dict]) -> dict[tuple, str]:
    """表尾整表统计检测：返回 {(image_path, grid_row): reason}。

    判定条件（按 image_path 分组逐图判断）：
    1. 该行位于本图最后一个「镀膜工号/炉号非空」的数据行之后（表尾区）；
    2. 行内镀膜工号与炉号两格都在且都为空（两列都印了格子但没填；
       缺格的行判定依据不足，留给人工，不判）；
    3. 检验数量无有效数字（真实数据行必有检验数量，以此保护漏填工号的真实行）；
    4. 行内至少有一个非空格（纯空行无需处理）。
    """
    by_img: dict[str, dict[int, list[dict]]] = {}
    for r in records:
        img = str(r.get("image_path") or "")
        by_img.setdefault(img, {}).setdefault(int(r.get("grid_row") or 0), []).append(r)
    out: dict[tuple, str] = {}
    reason = "表尾跨格整表统计（镀膜工号/炉号全空+检验数量无数值），按约定不识别（等价 NA）"
    for rows in by_img.values():
        last_real = None
        for gr in sorted(rows):
            if any(str(it.get("field_name") or "") in _TAIL_ANCHOR_FIELDS
                   and not _tail_cell_empty(it) for it in rows[gr]):
                last_real = gr
        if last_real is None:
            continue
        for gr in sorted(rows):
            if gr <= last_real:
                continue
            group = rows[gr]
            anchors = {str(it.get("field_name") or ""): it for it in group
                       if str(it.get("field_name") or "") in _TAIL_ANCHOR_FIELDS}
            # 两格都在且都为空才判（缺格依据不足，留人工）
            if set(anchors) != set(_TAIL_ANCHOR_FIELDS):
                continue
            if any(not _tail_cell_empty(it) for it in anchors.values()):
                continue
            qty = [it for it in group if str(it.get("field_name") or "") == _TAIL_QTY_FIELD]
            if any(_TAIL_NUM_RE.fullmatch(str(it.get("raw_ocr") or "").strip())
                   or _TAIL_NUM_RE.fullmatch(str(it.get("final_value") or "").strip()) for it in qty):
                continue
            if all(_tail_cell_empty(it) for it in group):
                continue
            out[(str(group[0].get("image_path") or ""), gr)] = reason
    return out


# ---- 空值自动 / 一键 NA（用户 2026-12-31 约定）----
# OCR 与 VLM 均判空 → 直接 tag NA；NA 等价空值不进训练数据（delivery.sync_training 跳过）。
_NA_EMPTY_OCR = {"", "_", "-", "--", "—", "－", "一", "/", "//", "\\",
                 "／", "＼", "na", "null", "none", "空", "。", "."}
_NA_EMPTY_VLM = {"", "空", "空白", "无", "none", "null", "n/a", "na",
                 "-", "--", "---", "—", "－", "（）", "()"}
NA_AUTO_REASON = "OCR 与 VLM 均判空，自动标记 NA（空值不进训练）"


def _is_na_empty_ocr(value) -> bool:
    return str(value if value is not None else "").strip().lower() in _NA_EMPTY_OCR


def _vlm_any_nonempty(candidates_json) -> bool:
    """VLM 候选中是否出现非空值；无 VLM 候选视同 VLM 未给出有效值。"""
    try:
        cands = json.loads(candidates_json or "[]")
    except (TypeError, ValueError):
        return False
    if not isinstance(cands, list):
        return False
    for c in cands:
        if not isinstance(c, dict):
            continue
        if not str(c.get("source") or "").lower().startswith("vlm"):
            continue
        v = str(c.get("value") if c.get("value") is not None else "").strip().lower()
        if v not in _NA_EMPTY_VLM:
            return True
    return False


def auto_tag_na(con: sqlite3.Connection, project_root, batch_id: str,
                record_ids=None) -> dict:
    """OCR 为空且 VLM 无有效值的 pending 格直接 tag NA（走 review.decide 留审计可撤销）。

    record_ids 为 None 时扫描整批 pending；否则只处理指定记录。
    """
    from . import review  # noqa: PLC0415 - 避免模块级循环依赖

    sql = ("SELECT record_id, raw_ocr, suggested_candidates FROM review_records "
           "WHERE batch_id=? AND review_status='pending'")
    params: list = [batch_id]
    if record_ids is not None:
        ids = [str(rid) for rid in record_ids]
        if not ids:
            return {"tagged": 0, "skipped": 0}
        sql += " AND record_id IN (" + ",".join("?" for _ in ids) + ")"
        params.extend(ids)
    tagged = 0
    skipped = 0
    for r in con.execute(sql, params).fetchall():
        if not _is_na_empty_ocr(r["raw_ocr"]) or _vlm_any_nonempty(r["suggested_candidates"]):
            skipped += 1
            continue
        review.decide(
            con, project_root, r["record_id"], "submit", value="NA",
            reason=NA_AUTO_REASON, source="manual", reviewer="workbuddy:auto_na",
        )
        tagged += 1
    return {"tagged": tagged, "skipped": skipped}
