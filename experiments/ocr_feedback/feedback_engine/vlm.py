"""GLM VLM second-opinion candidates for flagged review records (Phase 2).

Design constraints (交接文档 §3 Phase 2):
- Only records flagged with OCR_LOW_CONFIDENCE / OCR_VOTE_DISAGREE / NUM_UNPARSEABLE.
- Crop the cell from the grid (hard: lines_v2 + fix_lines; daily: daily_lines +
  detect_col_shift), ask the VLM for that single cell, and write the answer into
  ``review_records.suggested_candidates`` as a candidate entry.
- NEVER touch ``final_value``, ``review_status`` or any production artifact.
- Any VLM failure becomes "no_opinion" for that record; it never blocks the run.
- The module itself only imports stdlib at import time; image/recognize imports
  are lazy so ``feedback_engine`` stays importable without third-party packages.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from .db import transaction
from .errors import FeedbackError
from .paths import resolve_under_root
from .vlm_client import DEFAULT_MODEL, VlmCallError, chat, encode_image_bytes, extract_json_object, get_api_key

TARGET_FLAGS = ("OCR_LOW_CONFIDENCE", "OCR_VOTE_DISAGREE", "NUM_UNPARSEABLE")
MAX_RECORDS_DEFAULT = 100000
DEFAULT_SLEEP = 0.2
EMPTY_MARKERS = {"", "空", "空白", "无", "none", "null", "n/a", "na", "-", "—", "--", "---", "－", "（）", "()"}


def candidate_source(model: str) -> str:
    return f"vlm:{model}"


def _parse_json(text, default):
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _canonical(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _require_batch(con: sqlite3.Connection, batch_id: str) -> sqlite3.Row:
    row = con.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
    if row is None:
        raise FeedbackError("BATCH_NOT_FOUND", f"批次不存在：{batch_id}", {"batch_id": batch_id})
    return row


def _flag_codes(row: sqlite3.Row) -> list[str]:
    flags = _parse_json(row["business_rule_flags"], [])
    out = []
    if isinstance(flags, list):
        for f in flags:
            if isinstance(f, dict) and f.get("code"):
                out.append(str(f["code"]))
    return out


def clean_vlm_value(value) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"', "`"):
        s = s[1:-1].strip()
    if s.strip().lower() in EMPTY_MARKERS:
        return ""
    return s


def _build_prompt(field_name: str, field_type: str, grid_row: int, kind: str) -> str:
    form = "加硬生产记录表" if kind == "hard" else "手写生产表单"
    if field_type == "number":
        return (
            f"这是{form}第 {grid_row} 行「{field_name}」数字单元格的裁剪图。"
            "请只辨认该单元格里的手写数字：只写阿拉伯数字（保留小数点）；若单元格空白写空字符串；"
            "不要猜测、不要补全、不要解释。"
            f'只输出一个 JSON 对象：{{"{field_name}": "..."}}'
        )
    return (
        f"这是{form}第 {grid_row} 行「{field_name}」单元格的裁剪图。"
        "请只转写该单元格里的手写内容：按原样转写，不要补全、不要翻译、不要臆测；"
        "若单元格空白写空字符串；不要解释。"
        f'只输出一个 JSON 对象：{{"{field_name}": "..."}}'
    )


def _parse_opinion(content: str, field_name: str) -> str:
    obj = extract_json_object(content)
    if field_name in obj:
        raw = obj[field_name]
    else:
        key = next((k for k in obj if str(k).strip() == field_name), None)
        if key is not None:
            raw = obj[key]
        elif len(obj) == 1:
            raw = next(iter(obj.values()))
        else:
            raise ValueError(f"响应 JSON 缺少字段 {field_name!r}：{list(obj)[:5]}")
    if raw is None:
        return ""
    if isinstance(raw, (dict, list, bool)):
        raise ValueError(f"字段 {field_name!r} 的值不是文本：{raw!r}")
    return clean_vlm_value(raw)


def _normalize_number_text(text: str, mod) -> str | None:
    """Return normalized number text, '' for blank, or None when unparseable."""
    if not text:
        return ""
    s = text.replace("：", ":").replace("，", ",").replace("。", ".")
    s = s.replace(" ", "")
    try:
        num = mod.parse_number(s)
    except Exception:  # noqa: BLE001
        num = None
    if num is None:
        return None
    try:
        return str(mod.fmt(num))
    except Exception:  # noqa: BLE001
        return str(num)


class _GridCache:
    """Lazy crop helper: per-image grid lines + image pixels, loaded once per run."""

    def __init__(self, root: Path):
        self.root = root
        self._mod = None
        self._grids: dict[str, dict] = {}
        self._images: dict[str, object] = {}

    def mod(self):
        if self._mod is None:
            # Avoid recognize.py picking up the repo's cp312 _pkgs when running on 3.13.
            if not os.environ.get("DSH_OCR_PKGS"):
                import tempfile

                os.environ["DSH_OCR_PKGS"] = tempfile.mkdtemp(prefix="ocrhc_empty_pkgs_")
            from evidence.ocr_adapter import load_recognize_module

            self._mod = load_recognize_module(self.root)
        return self._mod

    def _image(self, rel_path: str):
        if rel_path not in self._images:
            _, abs_path = resolve_under_root(self.root, rel_path, "image_path")
            if not abs_path.is_file():
                raise FileNotFoundError(rel_path)
            mod = self.mod()
            img = mod.imread_u(str(abs_path))
            if img is None:
                raise ValueError(f"无法读取图片：{rel_path}")
            self._images[rel_path] = img
        return self._images[rel_path]

    def _grid(self, rel_path: str, kind: str) -> dict:
        key = f"{kind}|{rel_path}"
        if key not in self._grids:
            mod = self.mod()
            img = self._image(rel_path)
            if kind == "hard":
                ys, xs0 = mod.lines_v2(img)
                xs, add, drop = mod.fix_lines(xs0)
                self._grids[key] = {"ys": ys, "xs": xs, "shift": 0, "row_offset": 0, "fix": [add, drop]}
            elif kind == "daily":
                ys, xs = mod.daily_lines(img)
                plan = mod.daily_cell_plan(img, ys, xs)
                self._grids[key] = {
                    "ys": ys,
                    "xs": xs,
                    "shift": int(plan["shift"]),
                    "merge_start": plan["merge_start"],
                    # dr_extract 的 row 是从第一个保留行(含误保留的表头带)顺序编号：
                    # 本批实测 row1 = ys[1]..ys[2]（二级表头带），row2 = 第一条数据行
                    "row_offset": 0,
                    "shift_mode": plan["mode"],
                    "shift_detail": plan["detail"],
                }
            else:
                self._grids[key] = {"ys": [], "xs": [], "shift": 0, "row_offset": 0, "unsupported": True}
        return self._grids[key]

    def locate(self, rel_path: str, kind: str, grid_row: int, grid_col: int):
        """Return (image, [x0, y0, x1, y1], reason). reason is None on success."""
        if kind not in ("hard", "daily"):
            return None, None, f"UNSUPPORTED_IMAGE_KIND:{kind}"
        try:
            img = self._image(rel_path)
            grid = self._grid(rel_path, kind)
        except FileNotFoundError:
            return None, None, "IMAGE_NOT_FOUND"
        except FeedbackError:
            raise
        except Exception as exc:  # noqa: BLE001
            return None, None, f"CROP_ERROR:{type(exc).__name__}:{exc}"
        if grid.get("unsupported"):
            return None, None, f"UNSUPPORTED_IMAGE_KIND:{kind}"
        ys, xs = grid["ys"], grid["xs"]
        band = int(grid_row) + int(grid["row_offset"])
        col = int(grid_col) + int(grid["shift"])
        # 逻辑列 → 物理格（加硬点+划伤 并格：合并列裁两格并集，其后列 +1）
        mstart = grid.get("merge_start")
        c0 = c1 = None
        if mstart is not None:
            merged_logical = int(mstart) - int(grid["shift"])
            if col == merged_logical:
                c0, c1 = int(mstart), int(mstart) + 2
            elif col > merged_logical:
                c0 = col + 1
        if c0 is None:
            c0, c1 = col, col + 1
        if band < 0 or band >= len(ys) - 1 or c0 < 0 or c1 >= len(xs):
            return None, None, (f"CROP_OUT_OF_GRID:band={band},col={col},"
                                f"bands={len(ys) - 1},cols={len(xs) - 1}")
        y0 = int(ys[band]) + 2
        y1 = int(ys[band + 1]) - 2
        x0 = int(xs[c0]) + 2
        x1 = int(xs[c1]) - 2
        if y1 - y0 < 8 or x1 - x0 < 4:
            return None, None, f"CROP_TOO_SMALL:{x0},{y0},{x1},{y1}"
        return img, [x0, y0, x1, y1], None

    def crop(self, rel_path: str, kind: str, grid_row: int, grid_col: int, bbox_override=None):
        """Return (jpeg_bytes, bbox, reason). reason is None on success."""
        if bbox_override is not None:
            try:
                img = self._image(rel_path)
                bbox = [int(v) for v in bbox_override]
                reason = None if len(bbox) == 4 else "BBOX_INVALID"
            except Exception as exc:  # noqa: BLE001
                img, bbox, reason = None, None, f"CROP_ERROR:{type(exc).__name__}:{exc}"
        else:
            img, bbox, reason = self.locate(rel_path, kind, grid_row, grid_col)
        if reason is not None:
            return None, None, reason
        x0, y0, x1, y1 = bbox
        crop = img[y0:y1, x0:x1]
        try:
            import cv2
        except Exception as exc:  # noqa: BLE001
            return None, None, f"CROP_ERROR:cv2:{exc}"
        # Small cell crops are upscaled so the VLM sees stroke detail.
        h, w = crop.shape[:2]
        if h < 90:
            scale = 2 if h < 55 else 1.5
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 92])
        if not ok:
            return None, None, "CROP_ENCODE_FAILED"
        return buf.tobytes(), bbox, None


def _select_targets(con, batch_id, record_ids=None, flag_codes=TARGET_FLAGS, limit=None):
    _require_batch(con, batch_id)
    wanted_ids = set(record_ids) if record_ids else None
    wanted_flags = set(flag_codes or TARGET_FLAGS)
    rows = con.execute(
        """SELECT r.*, i.kind AS image_kind
           FROM review_records r JOIN images i ON i.image_id = r.image_id
           WHERE r.batch_id = ? AND r.business_rule_flags <> '[]'
           ORDER BY r.image_path, r.grid_row, r.grid_col, r.field_name, r.record_id""",
        (batch_id,),
    ).fetchall()
    flagged = []
    non_pending = 0
    for row in rows:
        codes = set(_flag_codes(row))
        if not (codes & wanted_flags):
            continue
        if wanted_ids is not None and row["record_id"] not in wanted_ids:
            continue
        if row["review_status"] != "pending":
            non_pending += 1
            continue
        flagged.append(row)
    if limit is not None:
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise FeedbackError("VALIDATION_ERROR", "limit 必须是正整数", {"path": "limit", "got": limit})
        flagged = flagged[:limit]
    return flagged, non_pending


def _merge_candidate(existing_raw, source: str, candidate: dict):
    existing = _parse_json(existing_raw, [])
    if not isinstance(existing, list):
        existing = []
    kept = []
    for item in existing:
        if not isinstance(item, dict):
            continue
        if str(item.get("source", "")) == source:
            continue
        kept.append(item)
    new_list = kept + [candidate]
    return existing, new_list


def run_opinions(
    con: sqlite3.Connection,
    project_root: Path,
    batch_id: str,
    *,
    model: str | None = None,
    record_ids: list[str] | None = None,
    limit: int | None = None,
    dry_run: bool = False,
    sleep_seconds: float = DEFAULT_SLEEP,
    progress=None,
    gate=None,
    concurrency: int | None = None,
) -> dict:
    """Run VLM on flagged pending records; write candidates only. Returns result dict.

    progress(done, total)：每处理完一条调用一次，用于 UI 进度。
    gate() -> str | None：每条记录开始前调用；返回 "stop" 中断剩余队列（取消/超时），
    返回 None 继续（可在内部阻塞等待「打断恢复」）。中断时 result["interrupted"]=True。
    """
    model = model or os.environ.get("VLM_MODEL") or DEFAULT_MODEL
    source = candidate_source(model)
    flags = TARGET_FLAGS
    rows, non_pending = _select_targets(con, batch_id, record_ids=record_ids, flag_codes=flags, limit=limit)
    result = {
        "batch": batch_id,
        "model": model,
        "source": source,
        "dry_run": bool(dry_run),
        "selected": len(rows),
        "candidates_written": 0,
        "unchanged": 0,
        "no_opinion": 0,
        "skipped": 0,
        "skipped_non_pending": non_pending,
        "records": [],
        "warnings": [],
        "few_shot_enabled": True,
    }
    if dry_run or not rows:
        for row in rows:
            result["records"].append(
                {
                    "record_id": row["record_id"],
                    "image_path": row["image_path"],
                    "grid_row": row["grid_row"],
                    "grid_col": row["grid_col"],
                    "field_name": row["field_name"],
                    "field_type": row["field_type"],
                    "raw_ocr": row["raw_ocr"],
                    "final_value": row["final_value"],
                    "flags": _flag_codes(row),
                    "status": "planned",
                }
            )
        return result

    try:
        api_key = get_api_key(project_root)
    except VlmCallError as exc:
        raise FeedbackError("VALIDATION_ERROR", str(exc), exc.detail) from exc
    grids = _GridCache(project_root)
    mod = grids.mod()
    sleep_seconds = max(0.0, float(sleep_seconds or 0.0))
    if concurrency is None:
        try:
            concurrency = int(os.environ.get("VLM_CONCURRENCY", "3"))
        except ValueError:
            concurrency = 3
    conc = max(1, int(concurrency))
    tasks: list[tuple] = []
    handled = 0

    for idx, row in enumerate(rows):
        if gate is not None and gate() == "stop":
            result["interrupted"] = True
            break
        if progress is not None:
            progress(idx, len(rows))
        rec = {
            "record_id": row["record_id"],
            "image_path": row["image_path"],
            "grid_row": row["grid_row"],
            "grid_col": row["grid_col"],
            "field_name": row["field_name"],
            "field_type": row["field_type"],
            "raw_ocr": row["raw_ocr"],
            "final_value": row["final_value"],
            "flags": _flag_codes(row),
        }
        kind = row["image_kind"]
        bbox_override = _parse_json(row["bbox"], None) if "bbox" in row.keys() else None
        if bbox_override is not None and row["field_name"] == "炉号":
            # 炉号常写出格子：横向略微多读一点（与生产识别/单格重检同口径）
            _x0, _y0, _x1, _y1 = bbox_override
            _pad = min(18, max(6, int(round((_x1 - _x0) * 0.10))))
            bbox_override = [max(0, _x0 - _pad), _y0, _x1 + _pad, _y1]
        elif bbox_override is not None and row["field_name"] == "订单编号":
            # 订单编号手写普遍长、写出格：扁长框向右覆盖右侧镜片种类区域
            _x0, _y0, _x1, _y1 = bbox_override
            _pad = min(320, max(120, int(round((_x1 - _x0) * 1.0))))
            bbox_override = [_x0, _y0, _x1 + _pad, _y1]
        if bbox_override is not None:
            jpeg, bbox, reason = grids.crop(
                row["image_path"], kind, row["grid_row"], row["grid_col"],
                bbox_override=bbox_override,
            )
        else:
            # 生产路径禁止按 grid_row 静默推算坐标：缺提取期真实 bbox 显式跳过
            jpeg, bbox, reason = None, None, "BBOX_MISSING_OR_INVALID"
        if reason is not None:
            rec.update({"status": "skipped", "reason": reason})
            result["skipped"] += 1
            result["warnings"].append({"record_id": row["record_id"], "code": "CROP_SKIPPED", "message": reason})
            result["records"].append(rec)
            continue
        rec["crop"] = {"bbox": bbox, "kind": kind}
        prompt = _build_prompt(row["field_name"], row["field_type"], int(row["grid_row"]), kind)
        # 少样本：从已人工确认的同类裁图里取近例，让人工标注直接提升下一次 VLM 结果
        examples = []
        try:
            from . import memory as memory_mod
            examples = memory_mod.few_shot_examples(
                con, project_root, row["field_name"], row["field_type"],
                limit=int(os.environ.get("VLM_FEWSHOT_K", "3")), exclude_batch=batch_id,
            )
        except Exception:  # noqa: BLE001 - 记忆库失败不阻塞识别
            examples = []
        rec["few_shot"] = len(examples)
        messages = []
        if examples:
            ex_content = [{"type": "text", "text": (
                f"以下是同一字段「{row['field_name']}」已人工核对过的手写样本（OCR识别值 → 人工正确值），"
                "请参照这些笔迹和写法，按同样口径辨认后面的单元格："
            )}]
            for i, ex in enumerate(examples, 1):
                ex_content.append({"type": "image_url", "image_url": {"url": encode_image_bytes(ex["jpeg_bytes"], "image/jpeg")}})
                ex_content.append({"type": "text", "text": f"样本{i}：OCR={ex['raw_ocr']} → 正确={ex['truth']}"})
            messages.append({"role": "user", "content": ex_content})
        messages.append({
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": encode_image_bytes(jpeg, "image/jpeg")}},
                {"type": "text", "text": prompt},
            ],
        })
        tasks.append((row, rec, messages))

    def _run_one(item):
        row, rec, messages = item
        try:
            res = chat(model, messages, api_key, max_tokens=2048)
        except VlmCallError as exc:
            return rec, row, "VLM_CALL_FAILED", str(exc)
        except ValueError as exc:
            return rec, row, "VLM_PARSE_FAILED", str(exc)
        try:
            raw_value = _parse_opinion(res["content"], row["field_name"])
        except ValueError as exc:
            return rec, row, "VLM_PARSE_FAILED", str(exc)
        return rec, row, None, {
            "raw": raw_value,
            "elapsed": res.get("elapsed_seconds"),
            "usage": res.get("usage") or {},
        }

    def _fail(rec, row, reason, error):
        rec.update({"status": "no_opinion", "reason": reason, "error": error[:300]})
        result["no_opinion"] += 1
        result["warnings"].append({"record_id": row["record_id"], "code": reason, "message": error[:300]})
        result["records"].append(rec)

    def _finish(rec, row, payload):
        raw_value = payload["raw"]
        if row["field_type"] == "number":
            value = _normalize_number_text(raw_value, mod)
        else:
            value = raw_value
        if value is None:
            # 数字格 VLM 答案无法按生产规则解析（如裁图带表头印刷字）→ 不可用意见
            msg = f"数字格 VLM 返回无法按生产规则解析为数字（或超出单格上限）：{raw_value!r}"
            rec.update({"status": "no_opinion", "reason": "VLM_NON_NUMERIC", "error": msg, "vlm_raw": raw_value})
            result["no_opinion"] += 1
            result["warnings"].append({"record_id": row["record_id"], "code": "VLM_NON_NUMERIC", "message": msg[:300]})
            result["records"].append(rec)
            return
        is_empty = value == ""
        note = "（VLM 判为空）" if is_empty else ("" if value != str(row["final_value"] or "") else "（与当前值一致）")
        candidate = {
            "value": value,
            "reason": f"VLM {model} 二次识别候选{note}",
            "source": source,
        }
        existing, new_list = _merge_candidate(row["suggested_candidates"], source, candidate)
        changed = _canonical(existing) != _canonical(new_list)
        status = "candidate" if changed else "unchanged"
        if changed:
            with transaction(con):
                cur = con.execute(
                    "UPDATE review_records SET suggested_candidates = ? WHERE record_id = ? AND review_status = 'pending'",
                    (_canonical(new_list), row["record_id"]),
                )
            if cur.rowcount:
                result["candidates_written"] += 1
            else:
                status = "skipped"
                result["skipped"] += 1
        else:
            result["unchanged"] += 1
        rec.update(
            {
                "status": status,
                "candidate": candidate,
                "vlm_raw": raw_value,
                "elapsed_seconds": payload["elapsed"],
                "usage": payload["usage"],
            }
        )
        result["records"].append(rec)

    def _report():
        if progress is not None:
            progress(handled, len(rows))

    if conc > 1 and len(tasks) > 1:
        # 并发调 API：写库仍逐条短事务，限流由 chat 内置重试兜底
        from concurrent.futures import ThreadPoolExecutor, as_completed  # noqa: PLC0415

        with ThreadPoolExecutor(max_workers=min(conc, len(tasks)), thread_name_prefix="vlm") as pool:
            futs = [pool.submit(_run_one, t) for t in tasks]
            for fut in as_completed(futs):
                rec, row, err, payload = fut.result()
                if err is not None:
                    _fail(rec, row, err, payload)
                else:
                    _finish(rec, row, payload)
                handled += 1
                _report()
                if gate is not None and gate() == "stop":
                    result["interrupted"] = True
                    for f in futs:
                        f.cancel()
                    break
    else:
        for row, rec, messages in tasks:
            rec2, row2, err, payload = _run_one((row, rec, messages))
            if err is not None:
                _fail(rec2, row2, err, payload)
            else:
                _finish(rec2, row2, payload)
            handled += 1
            _report()
            if gate is not None and gate() == "stop":
                result["interrupted"] = True
                break
            if sleep_seconds > 0:
                time.sleep(sleep_seconds)

    if not result["warnings"]:
        result.pop("warnings", None)
    return result


def format_progress(result: dict) -> str:  # pragma: no cover - CLI helper for humans
    return (
        f"selected={result['selected']} written={result['candidates_written']} "
        f"unchanged={result['unchanged']} no_opinion={result['no_opinion']} skipped={result['skipped']}"
    )
