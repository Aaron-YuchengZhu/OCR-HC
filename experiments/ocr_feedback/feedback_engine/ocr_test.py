"""「识别」窗口后端：用指定模型对单张表照片跑一遍识别，返回逐行逐格结果（只读，不写复核库）。

- 模型：baseline = 生产默认 RapidOCR；或 runs/models/<id>/inference 下的训练模型（paddleocr.TextRecognition 加载）
- 任务在后台线程跑，前端轮询 /api/ocr/test/<job_id>
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

CAT_DIR = {"hard": "加硬生产记录表", "daily": "加硬镀膜镜片检验日报表"}
_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()
_SAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

MODEL_BASELINE = "baseline"


def _model_weights_ready(model_dir: Path) -> bool:
    try:
        for p in Path(model_dir).rglob("*"):
            if p.is_file() and p.suffix.lower() in (".pdiparams", ".pdmodel", ".onnx", ".json") and p.name != "inference.yml":
                return True
    except OSError:
        return False
    return False


def list_models(root: Path) -> list[dict]:
    out = [{"id": MODEL_BASELINE, "name": "基线 RapidOCR（生产默认）", "ready": True, "note": ""}]
    try:
        from . import train_jobs  # noqa: PLC0415

        for m in train_jobs.list_models(root):
            mid = str(m.get("id") or "")
            if not mid:
                continue
            infer = Path(root) / "runs" / "models" / mid / "inference"
            ready = _model_weights_ready(infer)
            acc = m.get("best_accuracy")
            try:
                acc_txt = f" · 验证精度 {float(acc) * 100:.1f}%" if acc is not None else ""
            except (TypeError, ValueError):
                acc_txt = ""
            ver = str(m.get("version") or "")
            name = (f"{ver} · " if ver else "") + f"训练模型 {mid}{acc_txt}"
            out.append({"id": mid, "name": name, "ready": ready, "version": ver,
                        "note": "" if ready else "导出目录缺权重文件（只有 inference.yml，需重新导出）"})
    except Exception:  # noqa: BLE001
        pass
    return out


def _make_rec_override(model_dir: Path):
    """用 paddleocr.TextRecognition 加载训练出的 rec 推理模型，包装成 recognize.cell_text 要的 rec 接口(.txts/.scores)。"""
    from paddleocr import TextRecognition  # noqa: PLC0415

    tr = TextRecognition(model_dir=str(model_dir))

    class _Wrap:
        def __init__(self):
            self.txts: list[str] = []
            self.scores: list[float] = []

        def __call__(self, img):
            res = tr.predict(img) or []
            txts: list[str] = []
            scores: list[float] = []
            for item in res:
                d = None
                v = getattr(item, "json", None)
                if callable(v):
                    try:
                        v = v()
                    except Exception:  # noqa: BLE001
                        v = None
                if isinstance(v, dict):
                    d = v
                if d is None and isinstance(item, dict):
                    d = item
                if d is None:
                    try:
                        d = dict(item)
                    except Exception:  # noqa: BLE001
                        d = None
                if not isinstance(d, dict):
                    continue
                t = d.get("rec_text")
                if t is None:
                    t = d.get("text", "")
                s = d.get("rec_score")
                if s is None:
                    s = d.get("score", 0) or 0
                txts.append(str(t))
                try:
                    scores.append(float(s))
                except (TypeError, ValueError):
                    scores.append(0.0)
            self.txts = txts
            self.scores = scores
            return self

    return _Wrap()


def build_result(evidence: dict, metrics: dict | None = None) -> dict:
    """evidence → 逐行逐列表格数据。"""
    recs = evidence.get("records") or []
    rows: dict[int, dict[str, dict]] = {}
    field_col: dict[str, int] = {}
    for r in recs:
        try:
            gr = int(r.get("grid_row") or 0)
            gc = int(r.get("grid_col") or 0)
        except (TypeError, ValueError):
            continue
        fn = str(r.get("field_name") or "")
        cell = {
            "field": fn,
            "col": gc,
            "text": r.get("raw_ocr") or "",
            "confidence": r.get("confidence"),
            "flags": [f.get("code") for f in (r.get("business_rule_flags") or []) if isinstance(f, dict)],
        }
        rowd = rows.setdefault(gr, {})
        old = rowd.get(fn)
        if old is None or (cell.get("confidence") or 0) > (old.get("confidence") or 0):
            rowd[fn] = cell
        field_col.setdefault(fn, gc)
    columns = [f for f, _ in sorted(field_col.items(), key=lambda kv: (kv[1], kv[0]))]
    row_list = [{"grid_row": gr, "cells": rows[gr]} for gr in sorted(rows)]
    confs = [c["confidence"] for row in row_list for c in row["cells"].values()
             if isinstance(c.get("confidence"), (int, float))]
    return {
        "columns": columns,
        "rows": row_list,
        "summary": {
            "records": len(recs),
            "rows": len(row_list),
            "avg_conf": round(sum(confs) / len(confs), 3) if confs else None,
            "elapsed": (metrics or {}).get("elapsed_seconds"),
            "image_elapsed": metrics,
        },
    }


def _worker(root: Path, job: dict, name: str, data_b64: str, category: str, model_id: str) -> None:
    base = root / "runs" / "ocr_tests" / job["id"]
    try:
        cat_dir = base / CAT_DIR[category]
        cat_dir.mkdir(parents=True, exist_ok=True)
        fn = _SAFE.sub("_", name or "image.jpg")
        if not fn.lower().endswith((".jpg", ".jpeg")):
            fn += ".jpg"
        (cat_dir / fn).write_bytes(base64.b64decode(data_b64))
        job["status"] = "running"
        job["message"] = "运行 OCR 识别…"
        from evidence.ocr_adapter import load_recognize_module, run_adapter  # noqa: PLC0415

        mod = load_recognize_module(root)
        if model_id and model_id != MODEL_BASELINE:
            model_dir = root / "runs" / "models" / model_id / "inference"
            if not (model_dir.is_dir() and _model_weights_ready(model_dir)):
                raise RuntimeError(f"模型 {model_id} 的导出目录缺权重文件（只有 inference.yml）：{model_dir}")
            engine = _make_rec_override(model_dir)
            mod.load_rec = lambda: engine  # type: ignore[assignment]
        out = base / "ocr_out"
        t0 = time.perf_counter()
        evidence, metrics = run_adapter(root, base, out, out / "ocr_evidence.json", mod=mod)
        metrics = dict(metrics or {})
        metrics["elapsed_seconds"] = round(time.perf_counter() - t0, 2)
        res = build_result(evidence, metrics)
        res["model"] = model_id or MODEL_BASELINE
        job["result"] = res
        job["status"] = "done"
        job["message"] = f"识别完成：{res['summary']['records']} 格 / {res['summary']['rows']} 行"
    except Exception as exc:  # noqa: BLE001
        job["status"] = "error"
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["message"] = "识别失败：" + str(exc)[:300]


def start_job(root: Path, category: str, name: str, data_b64: str, model_id: str = MODEL_BASELINE) -> dict:
    if category not in CAT_DIR:
        raise ValueError(f"未知表类型：{category}")
    job_id = "oc_" + uuid.uuid4().hex[:12]
    job = {
        "id": job_id,
        "status": "queued",
        "message": "排队中…",
        "model": model_id or MODEL_BASELINE,
        "category": category,
        "name": name,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "result": None,
        "error": None,
    }
    with _LOCK:
        _JOBS[job_id] = job
    t = threading.Thread(target=_worker, args=(root, job, name, data_b64, category, model_id), daemon=True,
                         name=f"ocr-test-{job_id}")
    job["thread"] = t
    t.start()
    return job


def get_job(job_id: str) -> dict | None:
    with _LOCK:
        return _JOBS.get(job_id)
