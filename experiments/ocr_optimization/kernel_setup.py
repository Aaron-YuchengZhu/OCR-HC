# -*- coding: utf-8 -*-
"""OCR-HC 实验环境固化：注册 kernel + 统一 sys.path / 路径常量。

命令行（用生产解释器建好的 venv 跑）：
    C:/Users/Administrator/AppData/Local/venvs/ocr-hc-exp/Scripts/python.exe kernel_setup.py
        -> 注册名为 ocr-hc-exp 的 ipykernel，并打印启动命令

Notebook 第一个 cell：
    from kernel_setup import bootstrap
    C = bootstrap()          # 返回路径常量字典，并把 sys.path / DSH_OCR_PKGS 配好
"""
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]                       # OCR-HC 项目根
SCRIPTS = ROOT / "production" / "加硬表识别" / "scripts"
DATA = ROOT / "production" / "加硬表识别" / "data"
PKGS = ROOT / "_pkgs"
IMAGE_DIR = ROOT / "data" / "source" / "手写生产表" / "加硬生产记录表"
IMAGE = IMAGE_DIR / "生产记录表1127夜班.jpg"
GOLDEN = DATA / "golden.json"
REPORTS = HERE / "reports"
ARTIFACTS = HERE / "data" / "artifacts"
KERNEL_NAME = "ocr-hc-exp"
KERNEL_DISPLAY = "Python (ocr-hc-exp)"


def bootstrap():
    """幂等：把生产依赖与实验模块放进 sys.path，设好 DSH_OCR_PKGS。"""
    # Jupyter kernel 的 stdout 是 OutStream，无 reconfigure；生产 recognize.py:12
    # import 时会调 sys.stdout.reconfigure(encoding="utf-8")。实验侧补一个空实现，
    # 不改生产代码、不触发文件写入，仅为让 import 在 kernel 里可用。
    if not hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure = lambda *a, **k: None
    os.environ["DSH_OCR_PKGS"] = str(PKGS)
    for p in (str(PKGS), str(SCRIPTS), str(HERE), str(HERE / "src")):
        if p not in sys.path:
            sys.path.insert(0, p)
    return dict(HERE=HERE, ROOT=ROOT, SCRIPTS=SCRIPTS, DATA=DATA, PKGS=PKGS,
                IMAGE_DIR=IMAGE_DIR, IMAGE=IMAGE, GOLDEN=GOLDEN,
                REPORTS=REPORTS, ARTIFACTS=ARTIFACTS)


def register_kernel():
    """把当前解释器注册成 Jupyter kernel（--user，不写项目目录）。"""
    bootstrap()
    cmd = [sys.executable, "-m", "ipykernel", "install", "--user",
           "--name", KERNEL_NAME, "--display-name", KERNEL_DISPLAY]
    subprocess.run(cmd, check=True)
    print("kernel registered:", KERNEL_NAME)
    print("start with:", sys.executable, "-m", "jupyter lab", str(HERE / "notebooks"))
    print("or:", sys.executable, "-m", "jupyter nbconvert --to notebook --execute <notebook>")


if __name__ == "__main__":
    register_kernel()
