"""导出 inference 模型的独立 CLI。

必须在独立进程里运行：静态图导出需要在 ``import paddle`` 之前设置环境变量
（旧 IR / PIR 模式选择、清理沙箱注入的 PYTHONPATH），主进程里 paddle 早已加载。

用法::

    python _export_cli.py --repo <PaddleOCR源码目录> --cfg <config.yml> \\
        --weights <best.pdparams> --out <输出目录>
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from feedback_engine.export_static import export_inference  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="导出 Paddle inference 模型")
    ap.add_argument("--repo", required=True, help="PaddleOCR 源码目录")
    ap.add_argument("--cfg", required=True, help="训练用 config.yml")
    ap.add_argument("--weights", required=True, help="训练权重 .pdparams")
    ap.add_argument("--out", required=True, help="输出目录")
    args = ap.parse_args()
    export_inference(
        repo=Path(args.repo),
        cfg_path=Path(args.cfg),
        weights=Path(args.weights),
        out_dir=Path(args.out),
        log=lambda msg: print(f"[export] {msg}", flush=True),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
