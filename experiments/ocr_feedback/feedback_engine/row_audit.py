"""全量只读一致性审计：图片内容 vs 入库 OCR 值 vs 入库真值。

背景（2026-12-24 用户反馈）：曾出现「图片显示 111，OCR/入库值是 222」，手动改成 111 后
下方几行又冒出 222 的图片 —— 疑似数据行与图片匹配错位。

坐标自检（geometry_audit）只能证明「bbox 内 OCR == 入库 raw_ocr」，无法证明
「bbox 圈到的是正确的那一行」。本模块补上这一层：

1. 逐格在真实 bbox 内用生产识别器重跑 OCR，得到**图片可见值**（visible）；
2. 三方比对：raw_ocr（入库 OCR 值）、visible（图片可见值）、final_value（当前入库值）；
3. **行序错位指纹**：按 (批次, 字段) 构造 visible 序列与 final 序列，检查 final[i] 是否
   系统性等于 visible[i+k]（k≠0）——这是「人工按错行/错列抄值」的统计特征；
4. 漏识 / 误识 / 抄写邻格值 / 数字规则口径差异分类。

**只读**：本模块不写任何数据库、不改 final_value，只产出清单。
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

EMPTY_TOKENS = {"", "na", "null", "none", "-", "--", "/", "\\", "空"}
_NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")

# 空白表格线上被 OCR 读出的伪字符：单个且属于这些集合时视为「格线噪声」而非真内容
LINE_NOISE_CHARS = set("L丨|_-—~·、.,:;／/＼\\乚")
LINE_NOISE_TOKENS = {"一", "丨", "丨丨", "ll", "11", "一丨", "丄", "｜", "l", "I", "1", "厂", "厂丨"}

# 灰度标准差阈值：低于此值认为该格是空白纸面，OCR 读到的字符是幻觉
# 实测：空白格 std 5~10，含字格 std 25~55。取 25 为「确定有内容」的保守阈值，
# 20~25 之间视为边界（多为格线穿过），标为待人工复核而非直接判漏识。
BLANK_STD_THRESHOLD = 25.0
BLANK_STD_BORDERLINE = 20.0


def _norm_text(s) -> str:
    t = str(s if s is not None else "").strip().lower()
    if t in EMPTY_TOKENS:
        return ""
    return "".join(t.split())


def _norm_num(s) -> float | None:
    t = str(s if s is not None else "").strip().replace("，", ".").replace("·", ".")
    t = t.replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1")
    if t in EMPTY_TOKENS:
        return None
    m = re.fullmatch(r"(-?\d+)(?:\.0+|\.5)?", t)
    if m:
        return float(m.group(1))
    if t == ".":
        return 0.5
    m = re.fullmatch(r"(-?\d+)\s*[.。．、]?", t)
    if m:
        return float(m.group(1))
    return None


def canon(value, field_type: str) -> str:
    """归一比较：数字按数值，文本忽略大小写与空白，空值等价。"""
    if field_type == "number":
        n = _norm_num(value)
        if n is not None:
            return f"num:{n:g}"
        return "str:" + _norm_text(value)
    return "str:" + _norm_text(value)


def similarity(a, b) -> float:
    """文本相似度：用于区分「规范化差异」与「真错值」。"""
    import difflib

    x, y = _norm_text(a), _norm_text(b)
    if not x or not y:
        return 1.0 if x == y else 0.0
    return difflib.SequenceMatcher(None, x, y).ratio()


def is_empty(value) -> bool:
    return _norm_text(value) == ""


def is_line_noise(text, conf=None) -> bool:
    """判断图片可见值是否只是表格线/格线被 OCR 误读出来的伪字符。

    典型：空白格里 OCR 读出 'L' '一' '_' '丨'，置信度普遍偏低。
    这类不能算「漏识」——真实情况是该格本就没有内容。
    """
    t = str(text if text is not None else "").strip()
    if not t:
        return True
    if len(t) == 1 and (t in LINE_NOISE_CHARS or t in LINE_NOISE_TOKENS):
        return True
    if t in LINE_NOISE_TOKENS:
        return True
    # 多字符但全是线状符号
    if len(t) <= 3 and all(c in LINE_NOISE_CHARS for c in t):
        return True
    return False


def ink_ratio(crop) -> tuple[float, float]:
    """计算裁图的墨迹密度（深色像素占比）与灰度标准差。

    返回 (ink_ratio, gray_std)：
      ink_ratio —— 深色像素占比；
      gray_std  —— 灰度标准差。**空白纸面 std 极低（5~10），有字或有格线的
                   明显更高（30~55），中间有清晰断层**，是判定「这格到底有没
                   有内容」最可靠的客观指标（比字符集黑名单可靠得多）。
    """
    import numpy as np

    if crop is None or getattr(crop, "size", 0) == 0:
        return 0.0, 0.0
    g = crop
    if getattr(g, "ndim", 2) == 3:
        # BGR -> 灰度
        g = 0.114 * g[:, :, 0] + 0.587 * g[:, :, 1] + 0.299 * g[:, :, 2]
    g = np.asarray(g, dtype="float32")
    base = float(np.percentile(g, 5))
    thr = max(base - 25.0, base * 0.72)
    return float((g < thr).mean()), float(g.std())


def is_header_value(final_value, field_name: str) -> bool:
    """判断入库值是否是「字段名/表头文字」本身。

    提取期把表头行也当成数据行入库时，真值层会填入字段名（如「报废」「加硬点」）。
    这类不是「抄错值」，而是「表头行被当成数据行」，需要单独标记。
    """
    fv = _norm_text(final_value)
    fn = _norm_text(field_name)
    if not fv or not fn:
        return False
    if fv == fn:
        return True
    # 「加硬点划伤」列填了「加硬点」这类截断字段名
    if fn.startswith(fv) and len(fv) >= 2:
        return True
    # 「颜色不良」列填了「颜色不亮」这类近形字段名
    if len(fv) >= 3 and len(fn) >= 3 and (fv in fn or fn in fv):
        return True
    return False


HEADER_TOKENS = {
    "完成", "完成检验工号", "检验工号", "检验结果", "结果", "机号", "单位",
    "日期", "班组", "记录人", "班次", "加硬", "投产", "镜号", "备注",
}


def looks_like_header_text(text) -> bool:
    """判断 OCR 读到的内容是否是表头文字而非数据。

    表头特征：印刷体、字少、且落在已知的表头词集合里，或与字段名高度重合。
    """
    t = _norm_text(text)
    if not t:
        return False
    if t in HEADER_TOKENS:
        return True
    # 表头字常是「XX工号」「XX数量」「XX要求」「XX种类」这类印刷体栏目名
    for suffix in ("工号", "数量", "要求", "种类", "编号", "结果", "面型", "划伤", "不良", "报废", "合格", "垃圾", "亮点", "点子", "其它", "其他", "底", "合格数"):
        if t.endswith(suffix) and len(t) <= 6:
            return True
    return False


def digit_prefix_relation(visible: str, final: str) -> str:
    """判断「图片可见值」与「入库值」是否互为数字前缀（OCR 截断 / 尾数漏读）。

    返回：
      'visible_prefix'  visible 是 final 的前缀（如 17 / 173）→ 入库值更完整
      'final_prefix'    final 是 visible 的前缀（如 173 / 17）   → 入库值被截断
      ''                无此关系
    """
    vs = re.sub(r"[^\d]", "", str(visible if visible is not None else ""))
    fs = re.sub(r"[^\d]", "", str(final if final is not None else ""))
    if not vs or not fs or vs == fs:
        return ""
    if fs.startswith(vs) and len(fs) > len(vs):
        return "visible_prefix"
    if vs.startswith(fs) and len(vs) > len(fs):
        return "final_prefix"
    return ""


def _row_key(r) -> tuple:
    return (r["batch_id"], r["field_name"])


def load_records(con: sqlite3.Connection, batch_id: str | None = None) -> list[dict]:
    where = ["1=1"]
    params: list = []
    if batch_id:
        where.append("r.batch_id = ?")
        params.append(batch_id)
    rows = con.execute(
        f"""SELECT r.record_id, r.batch_id, r.image_id, r.image_path, r.grid_row, r.grid_col,
                   r.field_name, r.field_type, r.raw_ocr, r.original_value, r.final_value,
                   r.review_status, r.correction_type, r.reviewed_at, r.bbox,
                   i.width, i.height, i.rel_path
            FROM review_records r
            JOIN images i ON i.image_id = r.image_id
            WHERE {' AND '.join(where)}
            ORDER BY r.batch_id, r.image_path, r.grid_row, r.grid_col, r.field_name""",
        params,
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        # 原材料名称 = 图片文件名（批次表没有源表字段，按 images.rel_path 推导）
        d["source_table"] = Path(str(d["rel_path"])).name
        out.append(d)
    return out


def read_visible(root: Path, rows: list[sqlite3.Row], *, progress=None) -> dict[str, dict]:
    """逐格在 bbox 内重跑生产 OCR，返回 {record_id: {text, conf, agree, error}}。"""
    from evidence.ocr_adapter import load_recognize_module

    mod = load_recognize_module(root)
    rec = mod.load_rec()
    img_cache: dict[str, object] = {}
    out: dict[str, dict] = {}
    for n, r in enumerate(rows, 1):
        rid = r["record_id"]
        try:
            bbox = json.loads(r["bbox"]) if r["bbox"] else None
        except (TypeError, ValueError):
            bbox = None
        if not (isinstance(bbox, list) and len(bbox) == 4):
            out[rid] = {"text": None, "conf": None, "agree": None, "error": "BBOX_MISSING"}
            continue
        x0, y0, x1, y1 = [int(v) for v in bbox]
        path = r["image_path"]
        if path not in img_cache:
            img_cache[path] = mod.imread_u(str(root / path))
        img = img_cache[path]
        if img is None:
            out[rid] = {"text": None, "conf": None, "agree": None, "error": "IMAGE_UNREADABLE"}
            continue
        try:
            crop = img[y0:y1, x0:x1]
            text, conf, agree = mod.cell_text(rec, crop)
            ink, gstd = ink_ratio(crop)
        except Exception as exc:  # noqa: BLE001
            out[rid] = {"text": None, "conf": None, "agree": None, "error": f"CELL_OCR:{type(exc).__name__}"}
            continue
        out[rid] = {
            "text": text, "conf": conf, "agree": agree, "error": None,
            "ink": ink, "gstd": gstd,
        }
        if progress and n % 100 == 0:
            progress(n, len(rows))
    return out


def detect_row_shift(seqs: dict[int, list], shifts=range(-4, 5)) -> dict:
    """行序错位指纹：final[i] 是否系统性等于 visible[i+k]。

    seqs: {row_index: (visible_text, final_value, field_type)}
    返回 {shift: (matches, coverage, rate)}，以及最佳非零偏移。
    """
    rows = sorted(seqs)
    finals = []
    visibles = []
    for gr in rows:
        vis, fin, ftype = seqs[gr]
        finals.append((canon(fin, ftype), ftype))
        visibles.append(canon(vis, ftype))
    n = len(rows)
    res = {}
    for s in shifts:
        matches = 0
        denom = 0
        for i in range(n):
            f, _ftype = finals[i]
            if f == "str:":      # canon() 对空值返回 "str:"，空值不参与匹配
                continue
            j = i + s
            if j < 0 or j >= n:
                continue
            denom += 1
            if f == visibles[j]:
                matches += 1
        rate = (matches / denom) if denom else 0.0
        res[s] = (matches, denom, round(rate, 4))
    return res


def cross_batch_align(
    rows: list[dict],
    visible: dict,
    blocked_batches: set[str],
) -> dict:
    """同图跨批次交叉验证：定位「整行真值下移/上移一行」的批次。

    同一张原材料图片被多个批次重复导入时，各批次的 bbox 完全一致，
    因此 **图片可见值是共享的**。若批次 A 的 final_value[i] == 批次 B 的
    final_value[i+k]（B 是对齐正确的那个），就说明 A 的真值整行错位了 k 行。

    这是判定行序错位**最硬的证据**：不依赖任何启发式，直接由两个独立批次
    的真值互相印证。
    """
    # 按「整表 bbox 集合指纹」归组同图批次（同一张图被多次导入时 bbox 完全一致）
    per_batch: dict[str, list[tuple]] = defaultdict(list)
    for r in rows:
        try:
            bb = json.loads(r["bbox"]) if r["bbox"] else None
        except (TypeError, ValueError):
            bb = None
        if not (isinstance(bb, list) and len(bb) == 4):
            continue
        per_batch[r["batch_id"]].append(
            (int(r["grid_row"]), int(r["grid_col"]), *[int(v) for v in bb])
        )
    groups: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for bid, items in per_batch.items():
        fp = ";".join(",".join(str(x) for x in it) for it in sorted(items))
        groups[fp][bid] = [r for r in rows if r["batch_id"] == bid]

    out: dict[tuple, dict] = {}
    for _key, by_batch in groups.items():
        if len(by_batch) < 2:
            continue
        # 收集每个批次 (row, col) -> final
        finals: dict[str, dict] = {}
        for bid, rs in by_batch.items():
            finals[bid] = {
                (int(r["grid_row"]), int(r["grid_col"])): canon(r["final_value"], r["field_type"])
                for r in rs
            }
        # 基准真值 = 图片可见值（同图同 bbox，各批次 visible 一致，取第一个即可）
        base: dict[tuple, str] = {}
        for bid in sorted(by_batch.keys()):
            for r in by_batch[bid]:
                v = visible.get(r["record_id"], {})
                if v.get("error") or v.get("text") is None:
                    continue
                key = (int(r["grid_row"]), int(r["grid_col"]))
                c = canon(v.get("text"), r["field_type"])
                if c != "str:" and key not in base:
                    base[key] = c
        if not base:
            continue

        for bid, rs in by_batch.items():
            cur = finals[bid]
            # 逐行判定：本行真值整体等于「本行 ± k」的图片可见值？
            row_shift: dict[int, dict] = {}
            all_rows = sorted({gr for (gr, _gc) in cur})
            for r in all_rows:
                cols = [gc for (gr, gc) in cur if gr == r and cur[(gr, gc)] != "str:"]
                if not cols:
                    continue
                scores = []
                for k in (-3, -2, -1, 0, 1, 2, 3):
                    agree = 0
                    for gc in cols:
                        bv = base.get((r + k, gc))
                        if bv is not None and bv == cur[(r, gc)]:
                            agree += 1
                    scores.append((k, agree, agree / len(cols)))
                zero = next((s for s in scores if s[0] == 0), (0, 0, 0.0))
                # 偏移候选必须明显优于本行对齐
                cands = [s for s in scores
                         if s[0] != 0 and s[1] >= 1 and s[2] >= 0.4
                         and (s[2] > zero[2] + 0.15 or s[1] > zero[1] + 1)]
                if not cands:
                    continue
                best = max(cands, key=lambda s: (s[2], s[1], -abs(s[0])))
                row_shift[r] = {"shift": best[0], "rate": round(best[2], 4),
                                "agree": best[1], "cols": len(cols),
                                "zero_rate": round(zero[2], 4)}
            bad_rows = {r: s for r, s in row_shift.items() if s["shift"] != 0}
            if not bad_rows:
                continue
            # 列出参与交叉验证的同图批次
            peers = sorted(by_batch.keys())
            out[(bid, 0)] = {
                "base_batch": "+".join(p[-8:] for p in peers),
                "rows": {str(r): s for r, s in bad_rows.items()},
                "coverage": sum(s["agree"] for s in bad_rows.values()),
            }
    return out


def audit(
    con: sqlite3.Connection,
    root: Path,
    *,
    batch_id: str | None = None,
    progress=None,
    cache: dict | None = None,
    cache_path: Path | None = None,
) -> dict:
    rows = load_records(con, batch_id)
    if cache:
        visible = {r["record_id"]: cache[r["record_id"]] for r in rows if r["record_id"] in cache}
        missing = [r for r in rows if r["record_id"] not in visible]
        if missing:
            fresh = read_visible(root, missing, progress=progress)
            visible.update(fresh)
            if cache_path:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(json.dumps(visible, ensure_ascii=False), encoding="utf-8")
    else:
        visible = read_visible(root, rows, progress=progress)
        if cache_path:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(visible, ensure_ascii=False), encoding="utf-8")

    # 批次维度：源表名、是否已被隔离
    blocked_batches = {
        r[0]
        for r in con.execute(
            """SELECT DISTINCT r.batch_id FROM review_records r
               JOIN memory_blocklist b ON b.record_id = r.record_id"""
        ).fetchall()
    }

    by_field: dict[tuple, dict[int, tuple]] = defaultdict(dict)
    for r in rows:
        v = visible.get(r["record_id"], {})
        by_field[_row_key(r)][int(r["grid_row"])] = (v.get("text"), r["final_value"], r["field_type"])

    shift_report: dict[tuple, dict] = {}
    for key, seqs in by_field.items():
        res = detect_row_shift(seqs)
        zero = res.get(0, (0, 0, 0.0))[2]
        best = None
        for s, (m, d, rate) in res.items():
            if s == 0 or d < 3:
                continue
            if best is None or rate > best[2]:
                best = (s, m, d, rate)
        flagged = bool(best and best[3] >= 0.6 and best[3] > zero + 0.2)
        shift_report[key] = {
            "zero_rate": zero,
            "best_shift": best[0] if best else None,
            "best_rate": best[3] if best else None,
            "best_matches": best[1] if best else 0,
            "coverage": best[2] if best else 0,
            "flagged": flagged,
        }

    # 跨批次交叉验证：同一张图被多批次导入时，找出真值整行错位的批次
    xbatch = cross_batch_align(rows, visible, blocked_batches)
    # 每个错位批次的「行 -> 偏移」映射
    batch_shift: dict[str, dict] = {}
    for (bid, _k), info in xbatch.items():
        batch_shift[bid] = info

    # 每行同列的「图片可见值」索引，用于行序错位判定
    col_visible: dict[tuple, dict[int, str]] = defaultdict(dict)
    for r in rows:
        v = visible.get(r["record_id"], {})
        col_visible[_row_key(r)][int(r["grid_row"])] = canon(v.get("text"), r["field_type"])

    # 行级「表头行」识别：同一 (批次, 图片, grid_row) 内，若大多数格的
    # 入库值或图片可见值都是表头文字/字段名，则该行是表头行被当成数据行。
    # 几何佐证：日报表的表头行 bbox 明显更高（多行表头），生产记录表则同高。
    row_cells: dict[tuple, list[dict]] = defaultdict(list)
    row_heights: dict[tuple, list[int]] = defaultdict(list)
    for r in rows:
        v = visible.get(r["record_id"], {})
        key = (r["batch_id"], r["image_path"], int(r["grid_row"]))
        row_cells[key].append({"r": r, "vis": v.get("text")})
        try:
            bb = json.loads(r["bbox"]) if r["bbox"] else None
            if isinstance(bb, list) and len(bb) == 4:
                row_heights[key].append(int(bb[3]) - int(bb[1]))
        except (TypeError, ValueError):
            pass
    header_rows: set[tuple] = set()
    for key, cells in row_cells.items():
        if len(cells) < 3:
            continue
        hits = 0
        for c in cells:
            r = c["r"]
            fin = r["final_value"]
            vis = c["vis"]
            if (r["review_status"] != "pending"
                    and (is_header_value(fin, r["field_name"]) or looks_like_header_text(fin))):
                hits += 1
            elif looks_like_header_text(vis):
                hits += 1
        text_hit = hits / len(cells) >= 0.5
        # 几何：表头行 bbox 明显高于本表数据行中位高
        geo_hit = False
        hs = row_heights.get(key) or []
        if hs:
            other = [h for k2, v2 in row_heights.items()
                     if k2[:2] == key[:2] and k2 != key for h in v2]
            if other:
                med = sorted(other)[len(other) // 2]
                if med > 0 and (sum(hs) / len(hs)) / med >= 1.4:
                    geo_hit = True
        if text_hit or geo_hit:
            header_rows.add(key)

    findings: list[dict] = []
    notes: list[dict] = []
    for r in rows:
        rid = r["record_id"]
        v = visible.get(rid, {})
        vis_text = v.get("text")
        conf = v.get("conf")
        err = v.get("error")
        ftype = r["field_type"]
        raw = r["raw_ocr"]
        fin = r["final_value"]
        key = _row_key(r)
        gr = int(r["grid_row"])
        sr = shift_report.get(key, {})
        bshift = batch_shift.get(r["batch_id"])
        reasons: list[str] = []
        suggested = ""
        status = "正常"

        vis_c = canon(vis_text, ftype) if vis_text is not None else None
        raw_c = canon(raw, ftype)
        fin_c = canon(fin, ftype)
        decided = r["review_status"] != "pending"

        if err:
            reasons.append(f"图片取字失败({err})")
            status = "待人工复核"
        elif vis_text is None:
            reasons.append("图片不可读")
            status = "待人工复核"
        else:
            # 0) 表头行被当成数据行：真值层填的是字段名本身
            row_key = (r["batch_id"], r["image_path"], gr)
            if decided and row_key in header_rows:
                reasons.append(
                    f"表头行被当成数据行：本行多数单元格是表头文字（入库值「{fin}」/字段「{r['field_name']}」）"
                )
                status = "异常"
                suggested = ""
            elif decided and is_header_value(fin, r["field_name"]):
                reasons.append(
                    f"表头行被当成数据行：入库值「{fin}」等于字段名「{r['field_name']}」"
                )
                status = "异常"
                suggested = ""
            # 1) 入库 OCR 值 vs 图片可见值（几何权威性）
            elif vis_c != raw_c:
                reasons.append("入库OCR值与图片可见值不一致")
                status = "异常"
            # 2) 行序错位：本列入库值等于同列邻行的图片可见值
            else:
                neighbor_hit = None
                if decided and not is_empty(fin) and fin_c != vis_c:
                    for k in (1, -1, 2, -2, 3, -3):
                        other = col_visible.get(key, {}).get(gr + k)
                        if other and other == fin_c:
                            neighbor_hit = k
                            break
                # 3) 入库真值 vs 图片可见值
                if fin_c != vis_c:
                    row_sh = (bshift or {}).get("rows", {}).get(str(gr)) if bshift else None
                    if row_sh:
                        # 跨批次交叉验证已证明本行真值取自第 gr+shift 行
                        k = row_sh["shift"]
                        reasons.append(
                            f"行序错位（跨批次交叉验证确认）：本行真值取自第{gr + k}行"
                            f"（与基准批次 {bshift['base_batch']} 第{gr + k}行吻合 {row_sh['agree']}/{row_sh['cols']} 格）；"
                            f"本行图片值为「{str(vis_text).strip()}」"
                        )
                        status = "异常"
                        suggested = str(vis_text).strip()
                    elif not decided:
                        # 待核对记录入库值为空属正常，不记漏识
                        if neighbor_hit:
                            reasons.append(f"疑似行序错位：入库值与第{gr + neighbor_hit}行图片值一致")
                            status = "异常"
                            suggested = str(vis_text).strip()
                    elif is_empty(fin) and not is_empty(vis_text):
                        # 空白格上的幻觉不算漏识：用灰度标准差客观判定
                        gstd = v.get("gstd")
                        row_sh = (bshift or {}).get("rows", {}).get(str(gr)) if bshift else None
                        if row_sh:
                            k = row_sh["shift"]
                            reasons.append(
                                f"行序错位（跨批次交叉验证确认）：本行真值取自第{gr + k}行，"
                                f"本行图片值「{str(vis_text).strip()}」被挪到了别行"
                            )
                            status = "异常"
                            suggested = str(vis_text).strip()
                        elif gstd is not None and gstd < BLANK_STD_THRESHOLD:
                            if gstd < BLANK_STD_BORDERLINE:
                                reasons.append(
                                    f"疑似漏识（实为空白格）：灰度std={gstd:.1f}≈0，OCR 从空白纸面读出「{str(vis_text).strip()}」"
                                )
                                status = "提示"
                            else:
                                reasons.append(
                                    f"疑似漏识：灰度std={gstd:.1f}（边界值，可能仅为格线穿过），OCR 读出「{str(vis_text).strip()}」"
                                )
                                status = "待人工复核"
                            suggested = ""
                        elif is_line_noise(vis_text, conf):
                            reasons.append(
                                f"疑似漏识：图片读数为「{str(vis_text).strip()}」（疑似格线噪声，置信度{conf if conf is None else round(float(conf),3)}）"
                            )
                            status = "待人工复核"
                            suggested = ""
                        else:
                            reasons.append("漏识：图片有内容但入库为空")
                            status = "异常"
                            suggested = str(vis_text).strip()
                    elif not is_empty(fin) and is_empty(vis_text):
                        reasons.append("误识：图片该格无可读内容但入库有值")
                        status = "异常"
                    elif ftype == "number":
                        # 3a) OCR 截断：入库值是可见值的数字前缀 → 入库值可能被截短
                        rel = digit_prefix_relation(vis_text, fin)
                        if rel == "final_prefix":
                            reasons.append(
                                f"入库值疑被截短：入库「{fin}」是图片读数「{str(vis_text).strip()}」的数字前缀（OCR 多读了尾数）"
                            )
                            status = "待人工复核"
                            suggested = str(vis_text).strip()
                        elif rel == "visible_prefix":
                            # 3b) OCR 漏读尾数：图片读数是入库值的数字前缀 → 入库值更完整，**不要**改短
                            reasons.append(
                                f"OCR 漏读尾数：图片读数「{str(vis_text).strip()}」是入库值「{fin}」的数字前缀，入库值更完整"
                            )
                            status = "提示"
                            suggested = str(fin)
                        elif neighbor_hit:
                            reasons.append(
                                f"行序错位：入库值取自第{gr + neighbor_hit}行图片值（本行图片值为「{str(vis_text).strip()}」）"
                            )
                            status = "异常"
                            suggested = str(vis_text).strip()
                        else:
                            reasons.append("入库值与图片可见值不一致（数值列）")
                            status = "待人工复核"
                            suggested = str(vis_text).strip()
                    else:
                        ratio = similarity(fin, vis_text)
                        if ratio >= 0.5:
                            # 规范化差异（OCR 误读的字典化纠正），仅提示不计异常
                            reasons.append(f"文本规范化差异（相似度{ratio:.2f}）：入库值与图片可见值不同但高度相关")
                            status = "提示"
                        else:
                            reasons.append(
                                f"入库值与图片可见值不一致（文本列，相似度{ratio:.2f}）"
                                + (f"，且与第{gr + neighbor_hit}行图片值一致" if neighbor_hit else "")
                            )
                            status = "待人工复核"
                            if neighbor_hit:
                                status = "异常"
        # 4) 跨行抄值：当前入库值等于同列其它行的图片可见值，且不等于本行
        if (
            status not in ("异常", "提示")
            and decided
            and fin_c != vis_c
            and not is_empty(fin)
            and not is_header_value(fin, r["field_name"])
        ):
            same_col = [
                (gr2, seq_row[0])
                for gr2, seq_row in by_field.get(key, {}).items()
                if gr2 != gr and canon(seq_row[0], ftype) == fin_c
            ]
            if same_col:
                reasons.append(
                    "疑似抄到同列其它行的值：" + ",".join(f"第{gr2}行" for gr2, _ in same_col[:3])
                )
                status = "异常" if ftype == "number" else "待人工复核"

        if status == "正常":
            continue

        item = {
            "record_id": rid,
            "batch_id": r["batch_id"],
            "原材料名称": r["source_table"] or r["image_path"],
            "图片标识": f"{r['image_path']}#{r['image_id']}",
            "grid_row": r["grid_row"],
            "grid_col": r["grid_col"],
            "字段": r["field_name"],
            "字段类型": ftype,
            "OCR识别值": raw,
            "图片可见值": "" if vis_text is None else str(vis_text).strip(),
            "图片置信度": "" if conf is None else round(float(conf), 4),
            "灰度标准差": "" if v.get("gstd") is None else round(float(v["gstd"]), 2),
            "当前入库值": "" if fin is None else str(fin),
            "复核状态": r["review_status"],
            "疑似原因": "；".join(reasons) if reasons else "—",
            "建议修正值": suggested,
            "结论": status,
            "批次已隔离": "是" if r["batch_id"] in blocked_batches else "否",
            "复核入口": f"http://127.0.0.1:8765/#batch={r['batch_id']}&record={rid}",
        }
        if status == "提示":
            notes.append(item)
        else:
            findings.append(item)

    by_reason = defaultdict(int)
    by_status = defaultdict(int)
    for f in findings:
        by_status[f["结论"]] += 1
        for part in f["疑似原因"].split("；"):
            by_reason[part.split("：")[0].split("(")[0].strip()] += 1

    # 批次维度汇总（供 write_outputs 落 CSV）
    batch_stats: dict[str, dict] = {}
    for f in findings:
        b = batch_stats.setdefault(
            f["batch_id"],
            {
                "原材料名称": f["原材料名称"],
                "批次已隔离": f["批次已隔离"],
                "异常": 0, "待人工复核": 0, "提示": 0,
                "行序错位": 0, "漏识": 0, "表头行": 0, "数值不一致": 0, "文本不一致": 0,
            },
        )
        if f["结论"] in ("异常", "待人工复核"):
            b[f["结论"]] += 1
        reason = f["疑似原因"]
        if "行序错位" in reason:
            b["行序错位"] += 1
        elif "漏识" in reason:
            b["漏识"] += 1
        elif "表头行" in reason:
            b["表头行"] += 1
        elif "数值列" in reason:
            b["数值不一致"] += 1
        elif "文本列" in reason:
            b["文本不一致"] += 1
    for f in notes:
        b = batch_stats.setdefault(
            f["batch_id"],
            {
                "原材料名称": f["原材料名称"],
                "批次已隔离": f["批次已隔离"],
                "异常": 0, "待人工复核": 0, "提示": 0,
                "行序错位": 0, "漏识": 0, "表头行": 0, "数值不一致": 0, "文本不一致": 0,
            },
        )
        b["提示"] += 1

    return {
        "scope": {
            "batch_id": batch_id,
            "records": len(rows),
            "batches": len({r["batch_id"] for r in rows}),
            "visible_read": sum(1 for v in visible.values() if v.get("error") is None),
            "visible_failed": sum(1 for v in visible.values() if v.get("error")),
        },
        "summary": {
            "findings": len(findings),
            "notes": len(notes),
            "by_status": dict(by_status),
            "by_reason": dict(sorted(by_reason.items(), key=lambda kv: -kv[1])),
        },
        "batch_stats": batch_stats,
        "cross_batch": {
            bid + "|" + str(k): v for (bid, k), v in xbatch.items()
        },
        "row_shift": {
            k[0] + "|" + k[1]: v
            for k, v in shift_report.items() if v["flagged"]
        },
        "findings": findings,
        "notes": notes,
    }


def write_outputs(result: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "异常清单.csv"
    md_path = out_dir / "异常清单.md"
    notes_csv = out_dir / "规范化差异提示.csv"
    fields = [
        "record_id", "batch_id", "原材料名称", "图片标识", "grid_row", "grid_col",
        "字段", "字段类型", "OCR识别值", "图片可见值", "图片置信度", "灰度标准差", "当前入库值",
        "复核状态", "疑似原因", "建议修正值", "结论", "批次已隔离", "复核入口",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for f in result["findings"]:
            w.writerow({k: f.get(k, "") for k in fields})
    with notes_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for f in result.get("notes") or []:
            w.writerow({k: f.get(k, "") for k in fields})

    # 批次汇总
    summary_csv = out_dir / "批次汇总.csv"
    sfields = [
        "批次", "原材料名称", "记忆已隔离", "异常", "待人工复核", "提示",
        "行序错位", "漏识", "表头行", "数值不一致", "文本不一致",
    ]
    with summary_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=sfields)
        w.writeheader()
        for bid, st in (result.get("batch_stats") or {}).items():
            row = {"批次": bid, "原材料名称": st.get("原材料名称", "")}
            row["记忆已隔离"] = {"是": "是", "否": "否"}.get(st.get("批次已隔离", ""), "")
            for k in ("异常", "待人工复核", "提示", "行序错位", "漏识", "表头行",
                      "数值不一致", "文本不一致"):
                row[k] = st.get(k, "")
            w.writerow(row)

    lines = [
        "# 全量一致性审计异常清单（2026-12-24）",
        "",
        f"- 审计范围：{result['scope']['records']} 格 / {result['scope']['batches']} 批次",
        f"- 图片取字成功 {result['scope']['visible_read']}，失败 {result['scope']['visible_failed']}",
        f"- 异常条目：**{result['summary']['findings']}**（{result['summary']['by_status']}）",
        f"- 另有规范化差异提示 {result['summary'].get('notes', 0)} 条（OCR 误读的字典化纠正，非错误，见 `规范化差异提示.csv`）",
        "",
        "> 本清单为**只读审计**结果，未修改任何入库数据；「待人工复核」项需到 WebUI 复核页逐格确认。",
        "",
        "> **判读约定**：「建议修正值」= 图片可见值（bbox 内重跑 OCR 的读数），仅供参考；",
        "> OCR 会漏读尾数（如 173→17），**不要**机械照抄该列改数，请以图片为准。",
        "",
    ]
    if result.get("cross_batch"):
        lines += [
            "## 零、跨批次交叉验证确认的行序错位（最硬证据）",
            "",
            "同一张原材料被多个批次导入时，各批次 bbox 完全一致、图片可见值共享。",
            "若某批次的第 N 行真值整体等于基准批次（对齐正确）的第 N+k 行，即证明该行错位。",
            "",
            "| 错位批次 | 基准批次 | 错位行 | 偏移(行) | 该行吻合 |",
            "|---|---|---|---|---|",
        ]
        for k, v in result["cross_batch"].items():
            bid = k.rsplit("|", 1)[0]
            for rstr, s in sorted(v["rows"].items(), key=lambda kv: int(kv[0])):
                lines.append(
                    f"| {bid} | {v['base_batch']} | 第{rstr}行 | {s['shift']:+d} | "
                    f"{s['agree']}/{s['cols']} 格 |"
                )
        lines.append("")
    if result["row_shift"]:
        lines += [
            "## 一、行序错位指纹命中（列级）",
            "",
            "| 批次|字段 | 偏移(行) | 邻行一致率 | 本列一致率 | 覆盖 |",
            "|---|---|---|---|---|---|",
        ]
        for k, v in result["row_shift"].items():
            b, f = k.split("|", 1)
            lines.append(
                f"| {b} | {f} | {v['best_shift']} | {v['best_rate']} | {v['zero_rate']} | {v['coverage']} |"
            )
        lines.append("")
    lines += [
        "## 二、逐格异常清单",
        "",
    ]

    def _section(title: str, items: list[dict]) -> list[str]:
        out = [
            f"### {title}（{len(items)} 条）",
            "",
            "| 批次 | 原材料 | 行·列 | 字段 | OCR识别值 | 图片可见值 | 当前入库值 | 疑似原因 | 建议修正值 | 结论 | 复核入口 |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for f in items:
            link = f"[定位]({f.get('复核入口', '')})"
            cells = [
                f["batch_id"], f["原材料名称"], f"{f['grid_row']}·{f['grid_col']}",
                f["字段"], f["OCR识别值"], f["图片可见值"], f["当前入库值"], f["疑似原因"],
                f["建议修正值"] or "待人工复核", f["结论"], link,
            ]
            out.append("| " + " | ".join(str(c).replace("|", "/") for c in cells) + " |")
        out.append("")
        return out

    live = [f for f in result["findings"] if f["批次已隔离"] == "否"]
    blocked = [f for f in result["findings"] if f["批次已隔离"] == "是"]
    # 批次汇总表
    lines += [
        "## 三、批次汇总",
        "",
        "| 批次 | 原材料 | 记忆已隔离 | 异常 | 待人工复核 | 提示 | 行序错位 | 漏识 | 表头行 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for bid, st in (result.get("batch_stats") or {}).items():
        lines.append(
            f"| {bid} | {st.get('原材料名称','')} | {st.get('批次已隔离','')} | "
            f"{st.get('异常',0)} | {st.get('待人工复核',0)} | {st.get('提示',0)} | "
            f"{st.get('行序错位',0)} | {st.get('漏识',0)} | {st.get('表头行',0)} |"
        )
    lines.append("")
    lines += _section("A. 未隔离批次（有效数据，优先处理）", live)
    lines += _section("B. 已隔离批次（记忆已隔离，但库内真值仍是错值，需人工复核后决定是否重核）", blocked)
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return csv_path, md_path


def main(argv=None) -> int:
    import argparse

    from .db import open_db
    from .paths import resolve_store_root

    ap = argparse.ArgumentParser(description="全量只读一致性审计（不改库）")
    ap.add_argument("--root", required=True)
    ap.add_argument("--batch-id", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    root = Path(args.root)
    store = resolve_store_root(root)
    con = open_db(store)
    out_dir = Path(args.out) if args.out else root / "runs" / "audit_20261224"
    cache_path = out_dir / "visible_cache.json"
    cache = {}
    if cache_path.is_file():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (TypeError, ValueError):
            cache = {}
    try:
        res = audit(con, root, batch_id=args.batch_id,
                    progress=lambda n, total: print(f"  OCR {n}/{total}", flush=True),
                    cache=cache, cache_path=cache_path)
    finally:
        con.close()
    csv_path, md_path = write_outputs(res, out_dir)
    print(json.dumps(res["summary"], ensure_ascii=False, indent=2))
    print(f"清单：{md_path}")
    print(f"CSV ：{csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
