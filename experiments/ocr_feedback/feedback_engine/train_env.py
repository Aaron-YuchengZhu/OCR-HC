"""训练解释器与子进程环境解析。

历史包袱：paddle / paddleocr / 训练依赖曾用 `pip install --target` 装进项目内的
`.paddle_env` `.paddle_gpu_env` `.paddleocr_env` `.paddle_train_deps`（合计约 5.9GB），
靠 PYTHONPATH 注入。CUDA 运行库 DLL 又在 `.paddle_gpu_env/nvidia/*/bin`，还要手动拼 PATH。

现在统一到 conda 环境，本模块负责两件事：

1. **解析用哪个解释器跑训练**（当前解释器 → conda 里带 GPU paddle 的环境 → 旧隔离目录兜底）
2. **组装子进程环境**（PYTHONPATH 指向 PaddleOCR 源码仓库，PATH 注入 CUDA 运行库 DLL）

只保留 `.paddle_train_repo`（PaddleOCR 源码，tools/train.py 与 configs/ 不在 wheel 里，
无法用 pip 包替代），其余隔离目录均可删除。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# 显式指定训练解释器（最高优先级）
TRAIN_PY_ENV = "OCRHC_TRAIN_PYTHON"

# 常见 conda 安装位置
_CONDA_HOME_NAMES = ("miniconda3", "anaconda3", "Miniconda3", "Anaconda3")
_CONDA_SYS_PATHS = (
    "C:/ProgramData/miniconda3",
    "C:/ProgramData/anaconda3",
    "C:/Program Files/Miniconda3",
    "C:/Program Files/Anaconda3",
    "D:/miniconda3",
    "D:/anaconda3",
)


def _conda_roots() -> list[Path]:
    """可能的 conda 安装根目录。"""
    roots: list[Path] = []
    exe = os.environ.get("CONDA_EXE", "").strip()
    if exe:
        roots.append(Path(exe).parent.parent)
    home = Path.home()
    for name in _CONDA_HOME_NAMES:
        roots.append(home / name)
    for p in _CONDA_SYS_PATHS:
        roots.append(Path(p))

    out: list[Path] = []
    seen: set[str] = set()
    for r in roots:
        try:
            rp = r.resolve()
        except OSError:
            continue
        key = str(rp).lower()
        if key in seen:
            continue
        seen.add(key)
        if (rp / "python.exe").is_file():
            out.append(rp)
    return out


def conda_pythons() -> list[Path]:
    """所有候选 conda 环境（含 base）的 python.exe。"""
    out: list[Path] = []
    for root in _conda_roots():
        envs = root / "envs"
        if envs.is_dir():
            try:
                for d in sorted(envs.iterdir()):
                    py = d / "python.exe"
                    if py.is_file():
                        out.append(py)
            except OSError:
                pass
        base = root / "python.exe"
        if base.is_file():
            out.append(base)
    return out


def has_gpu_paddle(py: Path) -> bool:
    """静态判断解释器是否装了 GPU 版 paddle。

    只查 site-packages 的 dist-info，不真的 import paddle —— 首次 import 会初始化
    CUDA 上下文，耗时数秒到数分钟，不能用在探测路径上。
    """
    prefix = Path(py).parent
    patterns = (
        "Lib/site-packages/paddlepaddle_gpu-*.dist-info",
        "lib/python*/site-packages/paddlepaddle_gpu-*.dist-info",
        "Lib/site-packages/paddlepaddle_gpu.dist-info",
    )
    for pat in patterns:
        try:
            if next(prefix.glob(pat), None) is not None:
                return True
        except OSError:
            continue
    return False


def resolve_train_python(root: Path) -> Path:
    """返回用于训练的解释器。

    优先级：
      1. 环境变量 OCRHC_TRAIN_PYTHON 显式指定
      2. 当前解释器自带 GPU paddle（已在 conda 环境里跑 WebUI 的情况）
      3. conda 各环境里第一个带 GPU paddle 的
      4. 找不到就返回当前解释器（后续运行期校验会明确报出缺 paddle-gpu）
    """
    explicit = os.environ.get(TRAIN_PY_ENV, "").strip()
    if explicit:
        p = Path(explicit)
        if not p.is_absolute():
            p = root / p
        if p.is_file():
            return p

    current = Path(sys.executable)
    if has_gpu_paddle(current):
        return current

    for py in conda_pythons():
        if has_gpu_paddle(py):
            return py

    return current


def site_packages(py: Path) -> Path | None:
    """解释器的 site-packages 目录。"""
    prefix = Path(py).parent
    for cand in (prefix / "Lib" / "site-packages",
                 prefix / "lib" / "python3.13" / "site-packages",
                 prefix / "lib" / "python3.12" / "site-packages",
                 prefix / "lib" / "python3.11" / "site-packages"):
        if cand.is_dir():
            return cand
    return None


def nvidia_dll_dirs(py: Path) -> list[str]:
    """该解释器对应的 CUDA 运行库 DLL 目录。

    conda 环境：<env>/Lib/site-packages/nvidia/*/bin
    旧隔离目录：<env>/nvidia/*/bin
    """
    prefix = Path(py).parent
    dirs: list[str] = []
    seen: set[str] = set()
    for base in (prefix / "Lib" / "site-packages" / "nvidia", prefix / "nvidia"):
        if not base.is_dir():
            continue
        try:
            children = sorted(base.glob("*/bin"))
        except OSError:
            continue
        for child in children:
            if not child.is_dir():
                continue
            s = str(child)
            if s not in seen:
                seen.add(s)
                dirs.append(s)
    return dirs


# Paddle GPU 3.4.0 编译于 CUDA 12（需要 cublas64_12.dll / cudnn64_9.dll 等），
# 而 RapidOCR / onnxruntime-gpu 用 CUDA 13。两者 DLL 同名版本冲突，按进程隔离：
# 只有训练子进程的 PATH 前置 E 盘这套 CUDA 12 运行库，WebUI 进程仍用 CUDA 13。
# 另：cuDNN 9.29 在 CUDA 13 驱动下会额外找 cublasLt64_13.dll，已在 cu12 的
# cublas/bin 里同时放了 cublas64_13.dll / cublasLt64_13.dll 兼容副本（不同文件名不冲突）。
CUDA12_DIR_ENV = "OCRHC_CUDA12_DIR"
CUDA12_ROOT = Path(os.environ.get(CUDA12_DIR_ENV) or "E:/OCR-HC-Train/cuda12_runtime")


def cuda12_dll_dirs(root: Path | None = None) -> list[str]:
    """Paddle 训练专用 CUDA 12 DLL 目录（E 盘集中存放）。"""
    base = Path(root) if root is not None else CUDA12_ROOT
    dirs: list[str] = []
    seen: set[str] = set()
    for parent in (base, base / "nvidia"):
        if not parent.is_dir():
            continue
        try:
            cands = ([parent] if (parent / "cublas64_12.dll").is_file() else []) + sorted(parent.glob("*/bin"))
        except OSError:
            continue
        for child in cands:
            if not child.is_dir():
                continue
            s = str(child)
            if s not in seen:
                seen.add(s)
                dirs.append(s)
    return dirs


def build_env(root: Path, py: Path) -> dict:
    """训练子进程的环境变量。

    PYTHONPATH **不继承**父进程的值，只放 PaddleOCR 源码仓库：
      - 依赖一律来自解释器自身的 site-packages
      - 父进程 PYTHONPATH 里可能混着别的工具注入的 sitecustomize（如沙箱守卫），
        被训练解释器加载后会污染甚至静默打断 CUDA 探测
    """
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)

    paths: list[str] = []
    repo = root / ".paddle_train_repo"
    if repo.is_dir():
        paths.append(str(repo))
    if paths:
        env["PYTHONPATH"] = os.pathsep.join(paths)

    # CUDA 12（Paddle）优先于 CUDA 13（ORT/RapidOCR），仅作用于训练子进程
    dlls = cuda12_dll_dirs() + nvidia_dll_dirs(py)
    if dlls:
        env["PATH"] = os.pathsep.join(dlls + [env.get("PATH", "")])

    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("FLAGS_call_stack_level", "2")
    return env


def _probe(py: Path, env: dict, code: str, timeout: int) -> tuple[int, str, str]:
    """跑一次探测子进程，返回 (退出码, stdout, stderr)。"""
    r = subprocess.run(
        [str(py), "-c", code],
        env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    return int(r.returncode or 0), (r.stdout or "").strip(), (r.stderr or "").strip()


def paddle_cuda_ok(py: Path, env: dict, timeout: int = 180) -> bool:
    """指定解释器的 paddle 是否真能跑 GPU。

    CUDA 上下文初始化偶发瞬时失败（进程无输出直接非零退出），因此失败时重试一次。
    """
    code = ("import paddle, sys; sys.exit(0 if paddle.device.is_compiled_with_cuda() "
            "and paddle.device.cuda.device_count() > 0 else 1)")
    for attempt in (1, 2):
        try:
            rc, out, err = _probe(py, env, code, timeout)
        except subprocess.TimeoutExpired:
            if attempt == 2:
                return False
            continue
        except Exception:  # noqa: BLE001
            return False
        if rc == 0:
            return True
        if attempt == 1:
            continue
        return False
    return False


def paddle_version(py: Path, env: dict, timeout: int = 180) -> str:
    """探测 paddle 版本与 CUDA 状态，用于日志展示。"""
    code = ("import paddle;"
            "print('paddle', paddle.__version__, '| cuda', paddle.device.is_compiled_with_cuda(),"
            " '| gpu', paddle.device.cuda.device_count())")
    for attempt in (1, 2):
        try:
            rc, out, err = _probe(py, env, code, timeout)
        except subprocess.TimeoutExpired:
            return f"探测 paddle 超时（{timeout}s）"
        except Exception as exc:  # noqa: BLE001
            return f"无法检测 paddle：{exc}"
        if out:
            return out
        if attempt == 1:
            continue
        detail = err[-300:] if err else "（子进程无任何输出）"
        return f"探测失败，退出码 {rc}：{detail}"
    return ""
