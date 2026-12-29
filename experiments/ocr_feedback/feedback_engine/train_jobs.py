"""训练任务管理（WebUI「训练」入口的后端）。

- 任务目录：``runs/trains/<job_id>/`` —— job.json / log.txt / dataset/ / config.yml / output/
- 真正干活的是子进程 ``feedback_engine.train_runner``（不拖住 WebUI 服务）
- 训练产物（PaddleOCR 导出的 inference model）在 ``runs/models/<job_id>/``

只依赖标准库；不导入 paddle/yaml（那些在 train_runner 子进程里用）。
"""

from __future__ import annotations

import json
import re
import os
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import train_env

TZ = timezone(timedelta(hours=8))
TRAINS_REL = Path("runs/trains")
MODELS_REL = Path("runs/models")
REC_GT_REL = Path("runs/training/rec_gt.txt")
ACTIVE_STATUSES = ("queued", "running")
_EMPTY_TRUTH = {"", "na", "null", "none", "-", "--", "—", "－", "空"}

_SPAWN_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def _job_dir(root: Path, job_id: str) -> Path:
    return Path(root) / TRAINS_REL / job_id


def _read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes  # noqa: PLC0415

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 数据集概览
# ---------------------------------------------------------------------------
def dataset_overview(con, root: Path) -> dict:
    """当前「可训练」数据体量：rec_gt 样本数 + 按字段分布；已软删除批次不计入。"""
    root = Path(root)
    gt = root / REC_GT_REL
    samples = 0
    try:
        if gt.is_file():
            with open(gt, encoding="utf-8") as fh:
                samples = sum(1 for line in fh if line.strip())
    except OSError:
        samples = 0
    train_dir = root / "runs" / "training"
    fields = 0
    try:
        if train_dir.is_dir():
            fields = sum(1 for d in train_dir.iterdir() if d.is_dir() and (d / "字形字典.csv").is_file())
    except OSError:
        fields = 0
    by_field: dict[str, int] = {}
    deleted_excluded = 0
    try:
        rows = con.execute(
            """SELECT r.field_name, COUNT(*) c
               FROM review_records r JOIN batches b ON b.batch_id = r.batch_id
               WHERE r.review_status IN ('confirmed','corrected','keep_original')
                 AND b.deleted_at IS NULL
               GROUP BY 1 ORDER BY c DESC"""
        ).fetchall()
        by_field = {str(r[0]): int(r[1]) for r in rows if str(r[0])}
        rows2 = con.execute(
            """SELECT COUNT(*) FROM review_records r JOIN batches b ON b.batch_id = r.batch_id
               WHERE r.review_status IN ('confirmed','corrected','keep_original')
                 AND b.deleted_at IS NOT NULL"""
        ).fetchone()
        deleted_excluded = int(rows2[0]) if rows2 else 0
    except Exception:  # noqa: BLE001
        pass
    return {
        "samples": samples,
        "fields": fields,
        "by_field": by_field,
        "deleted_excluded": deleted_excluded,
        "rec_gt": REC_GT_REL.as_posix(),
    }


# ---------------------------------------------------------------------------
# 任务
# ---------------------------------------------------------------------------
def _best_acc_from_log(log_path: Path) -> float | None:
    """从训练日志解析 best 验证精度（PaddleOCR 3.x：`best metric, acc: 0.53…`；旧：`best accuracy ...`）。"""
    try:
        text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    val = None
    for line in text.splitlines():
        m = re.search(r"best\s+metric,\s*acc:\s*([0-9.]+)", line, re.I)
        if m:
            try:
                val = float(m.group(1))
            except ValueError:
                pass
            continue
        if "best accuracy" in line.lower():
            try:
                val = float(line.strip().split()[-1])
            except ValueError:
                pass
    return val


def _sample_count(job_dir: Path, job: dict) -> int:
    st = _read_json(Path(job_dir) / "dataset" / "stats.json") or {}
    try:
        return int(st.get("total") or job.get("samples") or 0)
    except (TypeError, ValueError):
        return 0


def _advice_for(best_acc, params: dict, samples: int) -> dict | None:
    """训练完成后按验证精度给下一轮建议（多轮训练 / 调参）。"""
    if best_acc is None:
        return None
    try:
        acc = float(best_acc)
    except (TypeError, ValueError):
        return None
    try:
        epochs = int(params.get("epochs") or 30)
    except (TypeError, ValueError):
        epochs = 30
    try:
        lr = float(params.get("lr") or 0.0005)
    except (TypeError, ValueError):
        lr = 0.0005
    if acc < 0.6:
        ne, nl = min(500, epochs * 2), round(lr * 2, 6)
        text = (f"验证精度 {acc:.0%} 偏低：先补数据（当前 {samples} 条，<1000 很难），再做第二/多轮训练 "
                f"→ 建议 epochs×2（{ne}）、lr×2（{nl:g}）")
        p = {"epochs": ne, "lr": nl}
    elif acc < 0.8:
        ne, nl = min(500, int(epochs * 1.5)), round(lr * 0.6, 6)
        text = f"验证精度 {acc:.0%} 一般：加训练轮数、压小学习率 → epochs×1.5（{ne}）、lr×0.6（{nl:g}）"
        p = {"epochs": ne, "lr": nl}
    elif acc < 0.9:
        ne, nl = min(500, int(epochs * 1.3)), round(lr * 0.5, 6)
        text = f"验证精度 {acc:.0%} 可用：再训一轮 epochs×1.3（{ne}）、lr×0.5（{nl:g}），也可先去「识别」窗口实测"
        p = {"epochs": ne, "lr": nl}
    else:
        text = f"验证精度 {acc:.0%} 很好：直接去「识别」窗口用这个模型实测"
        p = {}
    return {"text": text, "params": p}


def _load_job(job_dir: Path) -> dict | None:
    job = _read_json(job_dir / "job.json")
    if not isinstance(job, dict):
        return None
    # 状态收敛：标着 running 但进程已不在 → 看有没有 metrics 决定 done/error
    if job.get("status") in ACTIVE_STATUSES:
        pid = job.get("pid")
        if pid and not _pid_alive(pid):
            metrics = _read_json(job_dir / "metrics.json")
            if isinstance(metrics, dict) and metrics.get("ok"):
                job["status"] = "done"
                job["message"] = job.get("message") or "训练完成"
            elif job.get("status") == "running" and not job.get("finished_at"):
                job["status"] = "error"
                job["message"] = job.get("message") or "训练进程已退出（未写结果，见日志）"
    if job.get("status") in ("done", "error"):
        if job.get("best_accuracy") is None:
            job["best_accuracy"] = _best_acc_from_log(job_dir / "log.txt")
        if job.get("advice") is None:
            job["advice"] = _advice_for(job.get("best_accuracy"), job.get("params") or {},
                                        _sample_count(job_dir, job))
    return job


def list_jobs(root: Path) -> list[dict]:
    base = Path(root) / TRAINS_REL
    out: list[dict] = []
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir(), key=lambda p: p.name, reverse=True):
        if not d.is_dir():
            continue
        job = _load_job(d)
        if job is not None:
            job.setdefault("id", d.name)
            out.append(job)
    return out


def get_job(root: Path, job_id: str, log_tail: int = 120) -> dict | None:
    d = _job_dir(root, job_id)
    job = _load_job(d)
    if job is None:
        return None
    log = ""
    try:
        p = d / "log.txt"
        if p.is_file():
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            log = "\n".join(lines[-int(log_tail):])
    except OSError:
        log = ""
    job["log_tail"] = log
    job["job_dir"] = (TRAINS_REL / job_id).as_posix()
    return job


def _spawn(root: Path, job_dir: Path) -> int | None:
    """起 train_runner 子进程；日志追加写 job_dir/log.txt。"""
    pkg_parent = Path(__file__).resolve().parents[1]  # experiments/ocr_feedback
    log_path = job_dir / "log.txt"
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    with open(log_path, "a", encoding="utf-8", errors="replace") as logf:
        kwargs = dict(
            cwd=str(pkg_parent),
            stdout=logf,
            stderr=subprocess.STDOUT,
            env=env,
            stdin=subprocess.DEVNULL,
        )
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "feedback_engine.train_runner", str(job_dir.resolve())],
            **kwargs,
        )
    return proc.pid


def create_job(root: Path, params: dict | None = None) -> dict:
    root = Path(root).resolve()
    params = dict(params or {})
    # 参数清洗 + 默认值
    try:
        epochs = int(params.get("epochs") or 30)
    except (TypeError, ValueError):
        epochs = 30
    epochs = max(1, min(500, epochs))
    try:
        val_ratio = float(params.get("val_ratio") if params.get("val_ratio") not in (None, "") else 0.1)
    except (TypeError, ValueError):
        val_ratio = 0.1
    try:
        test_ratio = float(params.get("test_ratio") if params.get("test_ratio") not in (None, "") else 0.1)
    except (TypeError, ValueError):
        test_ratio = 0.1
    val_ratio = max(0.0, min(0.4, val_ratio))
    test_ratio = max(0.0, min(0.4, test_ratio))
    try:
        lr = float(params.get("lr") or 0.0005)
    except (TypeError, ValueError):
        lr = 0.0005
    try:
        batch_size = int(params.get("batch_size") or 32)
    except (TypeError, ValueError):
        batch_size = 32
    batch_size = max(4, min(256, batch_size))
    clean = {
        "epochs": epochs,
        "val_ratio": val_ratio,
        "test_ratio": test_ratio,
        "lr": lr,
        "batch_size": batch_size,
        "pretrained_model": str(params.get("pretrained_model") or "").strip(),
        "model": str(params.get("model") or "PP-OCRv4_mobile_rec"),
    }
    name = str(params.get("name") or "").strip() or datetime.now(TZ).strftime("训练 %m-%d %H:%M")
    job_id = "t_" + datetime.now(TZ).strftime("%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4]
    job_dir = _job_dir(root, job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    job = {
        "id": job_id,
        "name": name[:60],
        "status": "queued",
        "created_at": _now(),
        "started_at": None,
        "finished_at": None,
        "message": "排队中…",
        "params": clean,
        "root": str(root),
        "pid": None,
    }
    _write_json(job_dir / "job.json", job)
    with _SPAWN_LOCK:
        pid = _spawn(root, job_dir)
        job["pid"] = pid
        _write_json(job_dir / "job.json", job)
    return job


def stop_job(root: Path, job_id: str) -> dict:
    job_dir = _job_dir(root, job_id)
    job = _load_job(job_dir)
    if job is None:
        raise FileNotFoundError(job_id)
    if job.get("status") not in ACTIVE_STATUSES:
        return {"ok": False, "message": f"任务不在运行中（当前 {job.get('status')}）"}
    pid = job.get("pid")
    killed = False
    if pid and _pid_alive(pid):
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                               capture_output=True, timeout=15)
            else:
                os.kill(int(pid), 15)
            killed = True
        except Exception:  # noqa: BLE001
            killed = False
    job["status"] = "stopped"
    job["finished_at"] = _now()
    job["message"] = "已手动停止"
    job.pop("scheduled_stop_at", None)
    _write_json(job_dir / "job.json", job)
    _cancel_timer(job_id)
    return {"ok": True, "killed": killed}


_TIMERS: dict[str, threading.Timer] = {}
_TIMER_LOCK = threading.Lock()


def _cancel_timer(job_id: str) -> None:
    with _TIMER_LOCK:
        t = _TIMERS.pop(job_id, None)
    if t is not None:
        t.cancel()


def _scheduled_stop_worker(root_str: str, job_id: str) -> None:
    _cancel_timer(job_id)
    try:
        stop_job(Path(root_str), job_id)
        job_dir = _job_dir(Path(root_str), job_id)
        job = _read_json(job_dir / "job.json")
        if isinstance(job, dict):
            job["status"] = "stopped"
            job["message"] = "已定时结束"
            _write_json(job_dir / "job.json", job)
    except Exception:  # noqa: BLE001 - 定时线程不得拖垮服务
        pass


def rename_job(root: Path, job_id: str, name: str) -> dict:
    job_dir = _job_dir(root, job_id)
    job = _load_job(job_dir)
    if job is None:
        raise FileNotFoundError(job_id)
    clean = str(name or "").strip()[:60]
    if not clean:
        raise ValueError("任务名称不能为空")
    job["name"] = clean
    _write_json(job_dir / "job.json", job)
    return job


def start_job(root: Path, job_id: str) -> dict:
    """重启已停止/失败的任务（复用原 job_dir 的 dataset / config.yml）。"""
    root = Path(root).resolve()
    job_dir = _job_dir(root, job_id)
    job = _load_job(job_dir)
    if job is None:
        raise FileNotFoundError(job_id)
    if job.get("status") in ACTIVE_STATUSES:
        return {"ok": False, "message": "任务已在运行中"}
    if not (job_dir / "config.yml").is_file():
        return {"ok": False, "message": "任务配置缺失，无法重启（请新建训练任务）"}
    for other in list_jobs(root):
        if other.get("id") != job_id and other.get("status") in ACTIVE_STATUSES:
            return {"ok": False, "message": f"已有训练任务在进行中：{other.get('id')}"}
    job["status"] = "queued"
    job["started_at"] = None
    job["finished_at"] = None
    job["message"] = "重新启动中…"
    job.pop("scheduled_stop_at", None)
    _write_json(job_dir / "job.json", job)
    with _SPAWN_LOCK:
        pid = _spawn(root, job_dir)
        job["pid"] = pid
        job["status"] = "running" if pid else "error"
        job["started_at"] = _now() if pid else None
        if not pid:
            job["message"] = "重启失败：无法启动训练子进程"
        _write_json(job_dir / "job.json", job)
    return {"ok": bool(pid), "job": job}


def delete_job(root: Path, job_id: str, *, delete_model: bool = False) -> dict:
    root = Path(root).resolve()
    job_dir = _job_dir(root, job_id).resolve()
    if job_dir.parent != (root / TRAINS_REL).resolve():
        raise ValueError("非法任务目录")
    job = _load_job(job_dir)
    if job is None:
        raise FileNotFoundError(job_id)
    if job.get("status") in ACTIVE_STATUSES:
        stop_job(root, job_id)
    _cancel_timer(job_id)
    shutil.rmtree(job_dir)
    model_deleted = False
    if delete_model:
        mdir = (root / MODELS_REL / job_id).resolve()
        if mdir.is_dir() and mdir.parent == (root / MODELS_REL).resolve():
            shutil.rmtree(mdir)
            model_deleted = True
    return {"ok": True, "deleted": job_id, "model_deleted": model_deleted}


def schedule_stop(root: Path, job_id: str, *, at: str | None = None,
                  after_minutes: float | None = None) -> dict:
    """设置定时结束：到点后停止训练子进程（写 stopped 状态）。"""
    job_dir = _job_dir(root, job_id)
    job = _load_job(job_dir)
    if job is None:
        raise FileNotFoundError(job_id)
    if job.get("status") not in ACTIVE_STATUSES:
        return {"ok": False, "message": "任务不在运行中，无法设置定时结束"}
    if at:
        dt = datetime.fromisoformat(str(at))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
    elif after_minutes is not None:
        dt = datetime.now(TZ) + timedelta(minutes=float(after_minutes))
    else:
        raise ValueError("需要指定 at 或 after_minutes")
    delay = (dt - datetime.now(TZ)).total_seconds()
    if delay <= 0:
        raise ValueError("定时结束时间必须晚于当前时间")
    job["scheduled_stop_at"] = dt.isoformat(timespec="seconds")
    _write_json(job_dir / "job.json", job)
    _cancel_timer(job_id)
    timer = threading.Timer(delay, _scheduled_stop_worker, (str(Path(root).resolve()), job_id))
    timer.daemon = True
    with _TIMER_LOCK:
        _TIMERS[job_id] = timer
    timer.start()
    return {"ok": True, "scheduled_stop_at": job["scheduled_stop_at"]}


def cancel_schedule(root: Path, job_id: str) -> dict:
    job_dir = _job_dir(root, job_id)
    job = _load_job(job_dir)
    if job is None:
        raise FileNotFoundError(job_id)
    _cancel_timer(job_id)
    job.pop("scheduled_stop_at", None)
    _write_json(job_dir / "job.json", job)
    return {"ok": True}


def restore_schedules(root: Path) -> None:
    """服务重启后恢复尚未到期的定时结束。"""
    now = datetime.now(TZ)
    for job in list_jobs(root):
        at = job.get("scheduled_stop_at")
        jid = job.get("id")
        if not at or not jid or job.get("status") not in ACTIVE_STATUSES:
            continue
        try:
            dt = datetime.fromisoformat(str(at))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=TZ)
            if dt <= now:
                stop_job(root, jid)
                continue
            schedule_stop(root, jid, at=dt.isoformat())
        except Exception:  # noqa: BLE001
            continue


def list_models(root: Path) -> list[dict]:
    base = Path(root) / MODELS_REL
    out: list[dict] = []
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir(), key=lambda p: p.name, reverse=True):
        if not d.is_dir():
            continue
        meta = _read_json(d / "meta.json") or {}
        meta.setdefault("id", d.name)
        meta["model_dir"] = (MODELS_REL / d.name).as_posix()
        if meta.get("best_accuracy") is None:
            meta["best_accuracy"] = _best_acc_from_log(Path(root) / TRAINS_REL / d.name / "log.txt")
        out.append(meta)
    # 版本 tag：按创建时间升序 v1、v2…（老的 v1），返回新的在前
    ordered = sorted(out, key=lambda m: (str(m.get("created_at") or ""), str(m.get("id") or "")))
    for i, m in enumerate(ordered, 1):
        m["version"] = f"v{i}"
    return list(reversed(ordered))


# ---------------------------------------------------------------------------
# 设备与自动推荐参数（训练页不用手工填一堆参数）
# ---------------------------------------------------------------------------
def detect_device() -> dict:
    """尽力探测 GPU（nvidia-smi）；并单独检测 paddle 构建是否支持 CUDA。"""
    hw = {"name": "", "vram_gb": None, "cuda": False, "source": "none"}
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
        )
        if r.returncode == 0 and (r.stdout or "").strip():
            line = (r.stdout or "").strip().splitlines()[0]
            parts = [x.strip() for x in line.split(",")]
            name = parts[0] if parts else ""
            vram = None
            if len(parts) > 1:
                try:
                    vram = round(float(parts[1]) / 1024.0, 1)
                except (TypeError, ValueError):
                    vram = None
            hw = {"name": name, "vram_gb": vram, "cuda": True, "source": "nvidia-smi"}
    except Exception:  # noqa: BLE001
        pass
    hw["paddle_cuda"] = _paddle_cuda_available()
    return hw


def _paddle_cuda_available() -> bool:
    """训练解释器的 paddle 是否真能跑 GPU；CPU 版 paddle 即使有显卡也只能跑 CPU。"""
    try:
        root = Path(__file__).resolve().parents[3]
        py = train_env.resolve_train_python(root)
        env = train_env.build_env(root, py)
        return train_env.paddle_cuda_ok(py, env, timeout=120)
    except Exception:  # noqa: BLE001
        return False


def _scan_pretrained(root: Path) -> list[str]:
    """自动找可用的 rec 预训练权重（.pdparams）。"""
    out: list[str] = []
    pre = Path(root) / "runs" / "pretrained"
    if pre.is_dir():
        for p in sorted(pre.rglob("*.pdparams")):
            out.append(p.relative_to(root).as_posix())
    tr = Path(root) / "runs" / "trains"
    if tr.is_dir():
        try:
            for d in sorted(tr.iterdir(), reverse=True):
                p = d / "output" / "best_accuracy.pdparams"
                if p.is_file():
                    out.append(p.relative_to(root).as_posix())
        except OSError:
            pass
    return out


def recommend_train(root: Path, con) -> dict:
    """按当前设备 + 数据量给出一组默认训练参数，并自动选预训练模型。"""
    ov = dataset_overview(con, root)
    dev = detect_device()
    vram = dev.get("vram_gb")
    n = int(ov.get("samples") or 0)
    if vram is None:
        batch = 8
    elif vram >= 20:
        batch = 64
    elif vram >= 10:
        batch = 32
    elif vram >= 6:
        batch = 16
    else:
        batch = 8
    if n < 500:
        epochs = 40
    elif n < 1500:
        epochs = 30
    elif n < 5000:
        epochs = 20
    else:
        epochs = 12
    lr = 0.001 if batch >= 64 else 0.0005
    try:
        nb = con.execute(
            "SELECT COUNT(DISTINCT r.batch_id) FROM review_records r JOIN batches b ON b.batch_id = r.batch_id "
            "WHERE r.review_status IN ('confirmed','corrected','keep_original') AND b.deleted_at IS NULL"
        ).fetchone()[0]
    except Exception:  # noqa: BLE001
        nb = 0
    ratio = 0.1 if nb >= 5 else (0.15 if nb >= 4 else 0.2)
    pre = _scan_pretrained(root)
    return {
        "device": dev,
        "samples": n,
        "batches": int(nb or 0),
        "params": {
            "epochs": epochs,
            "batch_size": batch,
            "lr": lr,
            "val_ratio": ratio,
            "test_ratio": ratio,
        },
        "pretrained": pre[0] if pre else "",
        "pretrained_candidates": pre[:10],
    }
