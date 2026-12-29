"""训练子进程：数据集快照 → 字符集/配置 → PaddleOCR rec 微调 → 导出 inference 模型。

由 ``train_jobs.create_job`` 以子进程方式启动::

    python -B -m feedback_engine.train_runner <job_dir>

日志直接打到 stdout（WebUI 已把子进程 stdout 接到 job_dir/log.txt）。
所有步骤都会把状态写回 job_dir/job.json（status/message）。
不修改 ``runs/training``、不修改标注数据，只读。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import traceback
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import train_env

TZ = timezone(timedelta(hours=8))


def _now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def _log(msg: str) -> None:
    print(f"[{datetime.now(TZ).strftime('%H:%M:%S')}] {msg}", flush=True)


class Job:
    def __init__(self, job_dir: Path):
        self.dir = job_dir
        self.json_path = job_dir / "job.json"
        self.data = json.loads(self.json_path.read_text(encoding="utf-8"))
        self.root = Path(self.data["root"]).resolve()
        self.params = self.data.get("params") or {}

    def update(self, **kv) -> None:
        self.data.update(kv)
        tmp = self.json_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.json_path)


def _import_yaml(job: Job):
    try:
        import yaml  # noqa: PLC0415
        return yaml
    except ImportError:
        # 当前解释器没有 yaml：退到训练解释器的 site-packages
        py = train_env.resolve_train_python(job.root)
        sp = train_env.site_packages(py)
        if sp is not None and str(sp) not in sys.path:
            sys.path.insert(0, str(sp))
        import yaml  # noqa: PLC0415
        return yaml


# ---------------------------------------------------------------------------
# 1) 数据集快照：按批次划分 train/val/test（同一张表的格子不跨集）
# ---------------------------------------------------------------------------
def _read_rec_gt(root: Path) -> list[tuple[str, str, str]]:
    """读 runs/training/rec_gt.txt → [(相对路径, 标签, 批次id)]。"""
    gt = root / "runs" / "training" / "rec_gt.txt"
    out: list[tuple[str, str, str]] = []
    if not gt.is_file():
        return out
    for raw in gt.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        parts = raw.split("\t")
        if len(parts) < 2:
            continue
        path = parts[0].strip()
        label = "\t".join(parts[1:]).strip()
        if not path or not label:
            continue
        batch = Path(path).parent.name
        out.append((path, label, batch))
    return out


def _split_by_batch(items: list[tuple[str, str, str]], val_ratio: float, test_ratio: float):
    by_batch: dict[str, list] = defaultdict(list)
    for it in items:
        by_batch[it[2]].append(it)
    total = len(items)
    order = sorted(by_batch.keys(), key=lambda b: (len(by_batch[b]), b))
    test_b, val_b = [], []
    acc = 0
    for b in order:
        if acc < total * test_ratio:
            test_b.append(b)
            acc += len(by_batch[b])
        else:
            break
    acc = 0
    for b in order[len(test_b):]:
        if acc < total * val_ratio:
            val_b.append(b)
            acc += len(by_batch[b])
        else:
            break
    train_b = [b for b in order if b not in test_b and b not in val_b]
    if not train_b:  # 批次太少：退化为 全量 train，val/test 各挑一个批次（重叠但至少能跑）
        train_b = order[:]
        if not val_b and order:
            val_b = order[:1]
        if not test_b and len(order) > 1:
            test_b = order[-1:]
    return {b: by_batch[b] for b in train_b}, {b: by_batch[b] for b in val_b}, {b: by_batch[b] for b in test_b}


def _write_list(path: Path, groups: dict[str, list]) -> int:
    lines = []
    for items in groups.values():
        for it in items:
            lines.append(f"{it[0]}\t{it[1]}")
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return len(lines)


def prepare_dataset(job: Job) -> dict:
    root, jdir = job.root, job.dir
    items = _read_rec_gt(root)
    if not items:
        raise RuntimeError("没有可训练数据：runs/training/rec_gt.txt 为空")
    val_ratio = float(job.params.get("val_ratio", 0.1) or 0)
    test_ratio = float(job.params.get("test_ratio", 0.1) or 0)
    train, val, test = _split_by_batch(items, val_ratio, test_ratio)
    ds = jdir / "dataset"
    ds.mkdir(parents=True, exist_ok=True)
    n_train = _write_list(ds / "train.txt", train)
    n_val = _write_list(ds / "val.txt", val or train)
    n_test = _write_list(ds / "test.txt", test) if test else 0
    # 字符集：标签里出现的全部字符（去空格），排序固定，保证多次训练映射一致
    chars = sorted({ch for _, label, _ in items for ch in label if ch != " "})
    (ds / "char_dict.txt").write_text("\n".join(chars) + "\n", encoding="utf-8")
    stats = {
        "total": len(items),
        "train": n_train,
        "val": n_val,
        "test": n_test,
        "charset": len(chars),
        "train_batches": sorted(train.keys()),
        "val_batches": sorted(val.keys()),
        "test_batches": sorted(test.keys()),
    }
    (ds / "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    return stats


# ---------------------------------------------------------------------------
# 2) 生成 PaddleOCR rec 训练配置
# ---------------------------------------------------------------------------
def _load_template(repo_dir: Path, model: str) -> Path:
    cand = repo_dir / "configs" / "rec" / "PP-OCRv4" / "PP-OCRv4_mobile_rec.yml"
    if model:
        for c in repo_dir.glob(f"configs/rec/**/{model}.yml"):
            return c
    if not cand.is_file():
        raise RuntimeError(f"找不到 PaddleOCR rec 配置模板：{cand}")
    return cand


def build_config(job: Job, stats: dict) -> Path:
    yaml = _import_yaml(job)
    repo = job.root / ".paddle_train_repo"
    template = _load_template(repo, str(job.params.get("model") or ""))
    cfg = yaml.safe_load(template.read_text(encoding="utf-8"))
    ds = job.dir / "dataset"
    out_dir = job.dir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    epochs = int(job.params.get("epochs") or 30)
    batch_size = int(job.params.get("batch_size") or 32)
    lr = float(job.params.get("lr") or 0.0005)
    steps_per_epoch = max(1, stats["train"] // max(1, batch_size))

    g = cfg.setdefault("Global", {})
    train_py = train_env.resolve_train_python(job.root)
    _log(f"训练设备: {'GPU' if train_env.has_gpu_paddle(train_py) else 'CPU'}"
         f"（解释器 {train_py.name}，运行期校验在 main()）")
    g["use_gpu"] = True  # 强制 GPU 训练；GPU 可用性由 main() 前置校验，绝不静默退化到 CPU
    g["epoch_num"] = epochs
    g["save_model_dir"] = str(out_dir)
    g["save_epoch_step"] = 1
    g["eval_batch_step"] = [0, steps_per_epoch]
    g["print_batch_step"] = 5
    g["character_dict_path"] = str(ds / "char_dict.txt")
    g["use_space_char"] = True
    g["distributed"] = False
    pretrained = str(job.params.get("pretrained_model") or "").strip()
    if pretrained:
        pp = Path(pretrained)
        if not pp.is_absolute():
            pp = job.root / pp
        if not (pp.with_suffix(".pdparams").is_file() or pp.is_file()):
            _log(f"警告：预训练权重不存在，将随机初始化：{pp}")
        pretrained = str(pp.with_suffix("")) if pp.suffix == ".pdparams" else str(pp)
    g["pretrained_model"] = pretrained or None
    g["save_res_path"] = str(out_dir / "predicts.txt")
    g["use_visualdl"] = False

    opt = cfg.get("Optimizer") or {}
    lr_cfg = opt.get("lr") or {}
    if isinstance(lr_cfg, dict):
        lr_cfg["learning_rate"] = lr
        if "warmup_epoch" in lr_cfg:
            lr_cfg["warmup_epoch"] = max(1, min(int(lr_cfg.get("warmup_epoch") or 5), max(1, epochs // 3)))

    tr = cfg.get("Train") or {}
    tr_ds = tr.get("dataset") or {}
    tr_ds["data_dir"] = str(job.root)
    tr_ds["label_file_list"] = [str(ds / "train.txt")]
    tr_loader = tr.get("loader") or {}
    tr_loader["batch_size_per_card"] = batch_size
    tr_loader["num_workers"] = 0 if os.name == "nt" else 2
    tr_sampler = tr.get("sampler") or {}
    if "first_bs" in tr_sampler:
        tr_sampler["first_bs"] = batch_size
    if "fix_bs" in tr_sampler:
        tr_sampler["fix_bs"] = True

    ev = cfg.get("Eval") or {}
    ev_ds = ev.get("dataset") or {}
    ev_ds["data_dir"] = str(job.root)
    ev_ds["label_file_list"] = [str(ds / "val.txt")]
    ev_loader = ev.get("loader") or {}
    ev_loader["batch_size_per_card"] = min(batch_size, 64)
    ev_loader["num_workers"] = 0 if os.name == "nt" else 2

    cfg_path = job.dir / "config.yml"
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return cfg_path


# ---------------------------------------------------------------------------
# 3) 训练 / 导出
# ---------------------------------------------------------------------------
def _train_env(job: Job, py: Path) -> dict:
    """训练子进程环境：依赖来自 py 自身的 site-packages，PYTHONPATH 只带 PaddleOCR 源码仓库。"""
    return train_env.build_env(job.root, py)


def _check_runtime(job: Job, env: dict, py: Path) -> tuple[bool, str]:
    info = train_env.paddle_version(py, env)
    ok = train_env.paddle_cuda_ok(py, env)
    return ok, info


def _paddle_cuda(env: dict, py: Path) -> bool:
    """实际 paddle 构建是否支持 CUDA（硬件有显卡 ≠ paddle-gpu 已安装）。"""
    return train_env.paddle_cuda_ok(py, env)


def run_training(job: Job, cfg_path: Path, env: dict, py: Path) -> int:
    repo = job.root / ".paddle_train_repo"
    cmd = [str(py), "tools/train.py", "-c", str(cfg_path)]
    _log("运行: " + " ".join(cmd) + f"  (cwd={repo})")
    r = subprocess.run(cmd, cwd=str(repo), env=env)
    return int(r.returncode or 0)


def _find_best_model(out_dir: Path) -> Path | None:
    for name in ("best_accuracy.pdparams", "best_accuracy.pdmodel", "latest.pdparams", "latest.pdmodel"):
        p = out_dir / name
        if p.is_file():
            return p
    cands = sorted(out_dir.glob("*.pdparams")) or sorted(out_dir.glob("*.pdmodel"))
    return cands[0] if cands else None


def _infer_weights_present(infer_dir: Path) -> bool:
    """导出目录里除 inference.yml 之外是否真的有模型权重文件。"""
    try:
        for p in Path(infer_dir).rglob("*"):
            if p.is_file() and p.suffix.lower() in (".pdiparams", ".pdmodel", ".json") and p.name != "inference.yml":
                return True
    except OSError:
        return False
    return False


def export_inference(job: Job, cfg_path: Path, env: dict, best_model: Path, py: Path,
                     progress=None) -> Path:
    """导出 inference 模型。

    走自研的静态图导出通道（feedback_engine/export_static.py），而不是 PaddleOCR
    官方的 tools/export_model.py：官方通道依赖 paddle 的 save 算子写盘，在 Windows
    含中文路径下会静默失败，导出目录里只剩 inference.yml。
    导出必须放在独立子进程里跑，因为它需要在 import paddle 之前设置环境变量。
    ``progress(pct, stage)`` 可选，用于 WebUI 实时展示导出进度。
    """
    repo = job.root / ".paddle_train_repo"
    model_dir = job.root / "runs" / "models" / job.dir.name
    infer_dir = model_dir / "inference"
    cli = Path(__file__).with_name("_export_cli.py")
    cmd = [
        str(py),
        str(cli),
        "--repo", str(repo),
        "--cfg", str(cfg_path),
        "--weights", str(best_model),
        "--out", str(model_dir),
    ]
    _log("导出 inference 模型: " + " ".join(cmd))
    phases = (
        ("权重加载完成", 30), ("静态图构建完成", 55), ("参数同步", 75),
        ("临时目录产物", 90), ("导出完成", 100),
    )
    if progress:
        progress(5, "启动导出进程")
    try:
        with subprocess.Popen(
            cmd, cwd=str(repo), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        ) as proc:
            for line in proc.stdout or []:
                text = line.rstrip()
                if text:
                    _log(text)
                if progress:
                    for kw, pct in phases:
                        if kw in text:
                            progress(pct, kw)
            rc = int(proc.wait() or 0)
    except Exception as exc:  # noqa: BLE001
        _log(f"export_cli 启动失败：{exc}")
        rc = -1
    try:
        _log("导出目录内容: " + ", ".join(sorted(p.name for p in infer_dir.iterdir())))
    except OSError:
        pass
    if rc == 0 and _infer_weights_present(infer_dir):
        _log("导出成功，权重文件已生成：" + str(infer_dir))
        return infer_dir
    _log(f"导出未产出权重文件（退出码 {rc}）")
    # 兜底：把训练权重拷到模型目录，便于以后手工导出
    try:
        shutil.copy2(best_model, model_dir / ("best_accuracy" + best_model.suffix))
    except OSError:
        pass
    return infer_dir


def _parse_best_accuracy(log_text: str) -> float | None:
    """从 PaddleOCR 训练日志里取 best 验证精度。

    PaddleOCR 3.x 的格式：`best metric, acc: 0.5312499446614641, is_float16: ...`；
    旧格式：`best accuracy ... <num>`。两种都认。
    """
    import re as _re
    val = None
    for line in log_text.splitlines():
        low = line.lower()
        m = _re.search(r"best\s+metric,\s*acc:\s*([0-9.]+)", low)
        if m:
            try:
                val = float(m.group(1))
            except ValueError:
                pass
            continue
        if "best accuracy" in low:
            try:
                val = float(line.strip().split()[-1])
            except ValueError:
                pass
    return val


def main(job_dir_str: str) -> int:
    job_dir = Path(job_dir_str)
    job = Job(job_dir)
    log_path = job_dir / "log.txt"
    try:
        job.update(status="running", started_at=_now(), pid=os.getpid(), message="准备数据集…")
        _log("训练任务开始：" + str(job.data.get("name")))
        stats = prepare_dataset(job)
        _log(f"数据快照: total={stats['total']} train={stats['train']} val={stats['val']} test={stats['test']} "
             f"charset={stats['charset']} | test批次={stats['test_batches']}")
        job.update(message="生成训练配置…")
        cfg_path = build_config(job, stats)
        _log("配置已生成: " + str(cfg_path))
        py = train_env.resolve_train_python(job.root)
        _log("训练解释器: " + str(py))
        env = _train_env(job, py)
        ok, info = _check_runtime(job, env, py)
        _log("运行环境: " + info)
        if not ok:
            raise RuntimeError("训练环境不可用（需要 paddlepaddle-gpu）：" + info)
        if not _paddle_cuda(env, py):
            raise RuntimeError("当前 paddle 为 CPU 版，已禁止 CPU 训练：请在 conda 环境安装 paddlepaddle-gpu")
        job.update(message="训练中…")
        code = run_training(job, cfg_path, env, py)
        if code != 0:
            raise RuntimeError(f"tools/train.py 退出码 {code}，见日志")
        best = _find_best_model(job.dir / "output")
        if best is None:
            raise RuntimeError("训练结束但未找到 model 产物（best_accuracy/latest）")
        best_acc = _parse_best_accuracy(log_path.read_text(encoding="utf-8", errors="replace"))
        job.update(message="导出 inference 模型…")
        infer_dir = export_inference(job, cfg_path, env, best, py)
        model_dir = job.root / "runs" / "models" / job.dir.name
        meta = {
            "id": job.dir.name,
            "job_id": job.dir.name,
            "name": job.data.get("name"),
            "created_at": _now(),
            "samples": stats["total"],
            "train": stats["train"],
            "val": stats["val"],
            "test": stats["test"],
            "charset": stats["charset"],
            "epochs": int(job.params.get("epochs") or 0),
            "lr": float(job.params.get("lr") or 0),
            "model": job.params.get("model") or "",
            "best_accuracy": best_acc,
            "inference_dir": str(Path("runs/models") / job.dir.name / "inference"),
        }
        (model_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        (job.dir / "metrics.json").write_text(json.dumps(
            {"ok": True, "best_accuracy": best_acc, "best_model": str(best)}, ensure_ascii=False), encoding="utf-8")
        job.update(status="done", finished_at=_now(), message=(
            f"训练完成：best accuracy={best_acc if best_acc is not None else '?'} · 模型见 runs/models/{job.dir.name}"
        ))
        _log("训练完成。")
        return 0
    except Exception as exc:  # noqa: BLE001
        _log("训练失败：" + str(exc))
        traceback.print_exc()
        try:
            job.update(status="error", finished_at=_now(), message=f"失败：{exc}")
            (job.dir / "metrics.json").write_text(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
                                                  encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        return 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python -m feedback_engine.train_runner <job_dir>")
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
