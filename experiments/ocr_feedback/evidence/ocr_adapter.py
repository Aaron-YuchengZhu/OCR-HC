"""Read-only OCR adapter producing ``ocr_evidence/v1`` (T4).

It loads the production ``recognize.py`` module, runs its ``run()`` unchanged,
and hooks ``cell_text`` only to observe the per-view OCR votes.  No production
file is written and the production OCR output is byte-for-byte the normal one.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path

from feedback_engine.errors import FeedbackError
from feedback_engine.ingest import EVIDENCE_SCHEMA, validate_evidence

HARD_DIR = "加硬生产记录表"
DAILY_DIR = "加硬镀膜镜片检验日报表"
SUMMARY_DIR = "镀膜镜片检验日报表"
CATEGORIES = ((HARD_DIR, "hard"), (DAILY_DIR, "daily"), (SUMMARY_DIR, "summary"))
RECOGNIZE_REL = Path("production") / "加硬表识别" / "scripts" / "recognize.py"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        raise FeedbackError(
            "PATH_OUTSIDE_ROOT",
            f"路径不在项目根内：{path}",
            {"path": str(path), "root": str(root)},
        ) from None


class _TaggedStr(str):
    """A str carrying its index into the captured call list."""

    __slots__ = ("_call_idx",)


class _RecordingRec:
    """Proxy around the RapidOCR recognizer that records each view result."""

    def __init__(self, inner, sink):
        self._inner = inner
        self._sink = sink

    def __call__(self, img):
        res = self._inner(img)
        self._sink.append(res)
        return res


def _view_result(res, mod, numeric: bool) -> tuple[str, float, float | None]:
    txts = getattr(res, "txts", None)
    scores = getattr(res, "scores", None)
    if not txts:
        return "", 0.0, None
    scores = list(scores) if scores is not None else [0.0] * len(txts)
    k = max(range(len(txts)), key=lambda i: scores[i])
    text = str(txts[k])
    conf = round(float(scores[k]), 3)
    num = mod.parse_number(text) if numeric else None
    return text, conf, num


def _views_for(call: dict, mod, numeric: bool) -> list[dict]:
    views = []
    for i, res in enumerate(call["raw"]):
        text, conf, num = _view_result(res, mod, numeric)
        if i < 3:
            view, source = f"view_{i}", "normal"
        else:
            view, source = f"tight_{i - 3}", "tight"
        views.append({"view": view, "text": text, "num": num, "conf": conf, "source": source})
    return views


def _flags_for(cell: dict, field_type: str, conf: float | None) -> list[dict]:
    flags = []
    if cell.get("agree") is False:
        flags.append({"code": "OCR_VOTE_DISAGREE", "message": "多视图投票不一致"})
    if conf is not None and conf < 0.7:
        flags.append({"code": "OCR_LOW_CONFIDENCE", "message": "OCR 置信度低于 0.7"})
    if field_type == "number" and cell.get("num") is None:
        flags.append({"code": "NUM_UNPARSEABLE", "message": "数字格无法解析为数值"})
    return flags


def _fallback_call(calls: list[dict], cell: dict):
    """Find the captured call for a cell whose text lost its tag."""
    target = (str(cell.get("text", "")), cell.get("conf"), bool(cell.get("agree")))
    for call in calls:
        if (call["text"], call["conf"], call["agree"]) == target:
            return call
    return None


def _column_meta(kind: str, mod) -> tuple[list[str], set[str]]:
    if kind == "hard":
        return list(mod.COLS), set(mod.NUM_COLS)
    prof = mod.PROFILES["B"]
    return list(prof["cols"]), set(mod.NUM_SET["B"])


def build_records(extractions: list[dict], mod, root: Path, geom: dict | None = None) -> list[dict]:
    """Turn captured per-cell votes into ocr_evidence/v1 records."""
    records = []
    geom = geom or {}
    for ex in extractions:
        result = ex.get("result") or {}
        if "rows" not in result:
            continue
        cols, numeric_cols = _column_meta(ex["kind"], mod)
        col_index = {name: i for i, name in enumerate(cols)}
        image_rel = _rel(Path(ex["path"]), root)
        calls = ex.get("calls", [])
        for row in result["rows"]:
            for field, cell in row["cells"].items():
                raw = cell.get("text")
                if not isinstance(raw, str) or raw.strip() == "" or field not in col_index:
                    continue
                idx = getattr(raw, "_call_idx", None)
                call = calls[idx] if isinstance(idx, int) and 0 <= idx < len(calls) else None
                if call is None:
                    call = _fallback_call(calls, cell)
                if call is None:
                    continue
                field_type = "number" if field in numeric_cols else "text"
                conf = cell.get("conf")
                if conf is None:
                    conf = call["conf"]
                views = _views_for(call, mod, field_type == "number")
                text = str(raw)
                # 数字格备注噪声：raw 不是干净数字但能解析出唯一数值（如 粘：3 → 3）
                # 时，rule_value 预填纯数字（复核框直接 Enter 确认），并给同名候选。
                # 数字A/数字B 形式（126/7-5）除外：标注按原文保留，A+B 和只在
                # 识别端 num 与后续统计层生效。
                rule_value = None
                if (field_type == "number" and "/" not in text
                        and not re.fullmatch(r"[-+]?\d+(?:\.5)?", text.strip())):
                    num0 = mod.parse_number(text)
                    if num0 is not None:
                        f = float(num0)
                        rule_value = str(int(f)) if f.is_integer() else str(f)
                candidates = []
                if rule_value is not None:
                    candidates.append({
                        "value": rule_value,
                        "reason": "备注噪声只取数字",
                        "source": "rule:number_extract",
                    })
                # 订单编号扁长框候选：手写订单名长、常写出格压到右侧「镜片种类」列，
                # 生产端额外跑了横跨两列的扁长 OCR，作为候选供复核一键采纳。
                wide_text = str(cell.get("wide_text") or "").strip()
                if field == "订单编号" and wide_text and wide_text != text.strip() and len(wide_text) > len(text.strip()):
                    candidates.append({
                        "value": wide_text,
                        "reason": "订单编号扁长框（含右侧镜片种类区域）",
                        "source": "rule:order_wide",
                    })
                # 键用 (表类型, 相对路径, 保留行号)，避免不同类别同名图片互相覆盖坐标
                g = geom.get((ex["kind"], image_rel, int(row["row"]))) or {}
                bbox = (g.get("boxes") or {}).get(field)
                records.append(
                    {
                        "image_rel_path": image_rel,
                        "grid_row": int(row["row"]),
                        "grid_col": col_index[field],
                        "bbox": bbox,
                        "field_name": field,
                        "field_type": field_type,
                        "raw_ocr": text,
                        "original_value": text,
                        "rule_value": rule_value,
                        "confidence": float(conf),
                        "agree": bool(cell.get("agree")),
                        "views": views,
                        "views_source": "adapter" if views else "unavailable",
                        "business_rule_flags": _flags_for(cell, field_type, float(conf)),
                        "suggested_candidates": candidates,
                    }
                )
    return records


def collect_images(src: Path, root: Path, mod) -> list[dict]:
    images = []
    for category, kind in CATEGORIES:
        folder = src / category
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.jpg")):
            width = height = None
            try:
                img = mod.imread_u(str(path))
                if img is not None:
                    height, width = int(img.shape[0]), int(img.shape[1])
            except Exception:  # noqa: BLE001 - size is optional metadata
                pass
            images.append(
                {
                    "rel_path": _rel(path, root),
                    "sha256": sha256_file(path),
                    "width": width,
                    "height": height,
                    "kind": kind,
                }
            )
    return images


def scan_fingerprints(src: Path, root: Path) -> list[dict]:
    """Cheap image fingerprint scan (no OCR module) used to detect unchanged input."""
    out = []
    for category, kind in CATEGORIES:
        folder = src / category
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.jpg")):
            out.append(
                {
                    "rel_path": _rel(path, root),
                    "sha256": sha256_file(path),
                    "kind": kind,
                }
            )
    return out


def reusable_evidence(root: Path, src: Path, out: Path, evidence_path: Path):
    """Return an existing evidence object if it still matches the current input files."""
    if not evidence_path.is_file():
        return None
    try:
        ev = json.loads(evidence_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(ev, dict) or ev.get("schema") != EVIDENCE_SCHEMA:
        return None
    try:
        if ev.get("source_dir") != _rel(src, root) or ev.get("output_dir") != _rel(out, root):
            return None
        if ev.get("recognize_sha256") != sha256_file((root / RECOGNIZE_REL).resolve()):
            return None
        stored = [
            {"rel_path": i.get("rel_path"), "sha256": i.get("sha256"), "kind": i.get("kind")}
            for i in (ev.get("images") or [])
        ]
        if stored != scan_fingerprints(src, root):
            return None
        validate_evidence(ev, root)
    except Exception:  # noqa: BLE001 - any mismatch means "run OCR again"
        return None
    return ev


def load_recognize_module(root: Path):
    rec_path = (root / RECOGNIZE_REL).resolve()
    if not rec_path.is_file():
        raise FeedbackError(
            "ROOT_NOT_FOUND",
            f"未找到识别脚本：{RECOGNIZE_REL.as_posix()}",
            {"root": str(root)},
        )
    scripts_dir = str(rec_path.parent)
    sys.path.insert(0, scripts_dir)
    try:
        spec = importlib.util.spec_from_file_location("ocr_hc_recognize", rec_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except ImportError as exc:
        raise FeedbackError(
            "OCR_UNAVAILABLE",
            f"无法加载识别依赖：{exc}",
            {"recognize": str(rec_path)},
        ) from exc
    finally:
        try:
            sys.path.remove(scripts_dir)
        except ValueError:
            pass
    return mod


def run_adapter(root: Path, src: Path, out: Path, evidence_path: Path, mod=None, before_image=None) -> tuple[dict, dict]:
    """Run OCR unchanged, collect evidence, write ``evidence_path``. Returns (evidence, metrics)."""
    started = time.perf_counter()
    mod = mod or load_recognize_module(root)
    src_rel = _rel(src, root)
    out_rel = _rel(out, root)
    images = collect_images(src, root, mod)
    if not images:
        raise FeedbackError(
            "VALIDATION_ERROR",
            "照片目录下未找到可识别的 .jpg 图片",
            {"src": src_rel, "expected": [c for c, _ in CATEGORIES]},
        )
    rec_path = (root / RECOGNIZE_REL).resolve()
    recognize_sha = sha256_file(rec_path)

    state = {"calls": [], "extractions": [], "geom": {}}

    def geom_capture(fname, row_no, band, boxes):
        state["geom"][("__pending__", fname, int(row_no))] = {"band": int(band), "boxes": boxes}

    orig_hook = getattr(mod, "_EXTRACT_GEOM_HOOK", None)
    mod._EXTRACT_GEOM_HOOK = geom_capture
    orig_cell = mod.cell_text
    orig_extract = mod.extract
    orig_dr = mod.dr_extract

    def cell_capture(rec, crop):
        raw = []
        proxy = _RecordingRec(rec, raw)
        text, score, agree = orig_cell(proxy, crop)
        idx = len(state["calls"])
        state["calls"].append(
            {
                "text": str(text),
                "conf": round(float(score), 3),
                "agree": bool(agree),
                "raw": raw,
            }
        )
        tagged = _TaggedStr(text if isinstance(text, str) else str(text))
        tagged._call_idx = idx
        return tagged, score, agree

    def _rebase_geom(kind: str, path: str):
        image_rel = _rel(Path(path), root)
        for k in [k for k in state["geom"] if k[0] == "__pending__"]:
            state["geom"][(kind, image_rel, k[2])] = state["geom"].pop(k)

    def _before_image(path):
        if before_image is not None:
            before_image(str(path), len(state["extractions"]), len(images))

    def extract_capture(path, rec, cats=None):
        _before_image(path)
        state["calls"] = []
        res = orig_extract(path, rec, cats)
        _rebase_geom("hard", path)
        state["extractions"].append(
            {"kind": "hard", "path": path, "result": res, "calls": state["calls"]}
        )
        return res

    def dr_capture(path, rec, use_anchors=True):
        _before_image(path)
        state["calls"] = []
        res = orig_dr(path, rec, use_anchors)
        _rebase_geom("daily", path)
        state["extractions"].append(
            {"kind": "daily", "path": path, "result": res, "calls": state["calls"]}
        )
        return res

    mod.cell_text = cell_capture
    mod.extract = extract_capture
    mod.dr_extract = dr_capture
    try:
        out.mkdir(parents=True, exist_ok=True)
        with redirect_stdout(sys.stderr):
            mod.run(str(src), str(out))
    finally:
        mod._EXTRACT_GEOM_HOOK = orig_hook
        mod.cell_text = orig_cell
        mod.extract = orig_extract
        mod.dr_extract = orig_dr

    records = build_records(state["extractions"], mod, root, geom=state["geom"])
    evidence = {
        "schema": EVIDENCE_SCHEMA,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source_dir": src_rel,
        "output_dir": out_rel,
        "recognize_sha256": recognize_sha,
        "ocr_engine": f"source:{recognize_sha[:8]}",
        "images": images,
        "records": records,
    }
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    metrics = {
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "images": len(images),
        "records": len(records),
        "evidence": _rel(evidence_path, root),
    }
    return evidence, metrics
