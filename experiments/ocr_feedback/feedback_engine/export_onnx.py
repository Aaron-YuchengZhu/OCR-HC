"""把 Paddle PIR inference 模型转成 ONNX，并用 onnxruntime 在验证集上核验。

用法（在 onnx312 环境执行，该环境需 paddlepaddle-gpu==3.0.0.dev20250426 +
paddle2onnx==2.1.0，Windows 上这套组合才与 paddle2onnx 的 C++ ABI 兼容）：

    python -m feedback_engine.export_onnx \
        --model-dir C:\\paddle_exports\\_exp_cli \
        --cfg <runs/trains/.../output/config.yml> \
        --val <runs/trains/.../dataset/val.txt> \
        --root <OCR-HC 根目录> \
        --val-n 60
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# 必须在 import paddle 之前清掉沙箱注入的 PYTHONPATH，并避开中文路径的 sitecustomize
os.environ.pop("PYTHONPATH", None)
os.environ.setdefault("PYTHONIOENCODING", "utf-8")


def convert(model_dir: Path, onnx_path: Path, opset: int = 13) -> Path:
    import paddle2onnx as p2o

    p2o.export(
        model_filename=str(model_dir / "inference.json"),
        params_filename=str(model_dir / "inference.pdiparams"),
        save_file=str(onnx_path),
        opset_version=opset,
        enable_onnx_checker=True,
    )
    return onnx_path


def validate(
    onnx_path: Path,
    cfg_path: Path,
    val_path: Path,
    root: Path,
    val_n: int = 60,
) -> tuple[int, int]:
    import cv2
    import numpy as np
    import onnxruntime as ort

    sys.path.insert(0, str(root / ".paddle_train_repo"))
    sys.path.insert(0, str(root / ".paddle_train_repo" / "tools"))
    from tools.program import load_config
    from ppocr.data.imaug.rec_img_aug import RecResizeImg
    from ppocr.postprocess import build_post_process

    cfg = load_config(str(cfg_path))
    post = build_post_process(cfg["PostProcess"], cfg["Global"])
    height = 48
    for tr in cfg["Eval"]["dataset"]["transforms"]:
        for name, body in tr.items():
            if "RecResizeImg" in name and "image_shape" in body:
                height = int(body["image_shape"][1])
    resize = RecResizeImg(image_shape=[3, height, 320])

    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    print("ONNX inputs:", [(i.name, i.shape) for i in sess.get_inputs()])
    print("ONNX outputs:", [(o.name, o.shape) for o in sess.get_outputs()])

    lines = [
        ln.strip()
        for ln in val_path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ][:val_n]

    correct = 0
    total = 0
    for ln in lines:
        parts = ln.split("\t")
        if len(parts) < 2:
            continue
        img_path, label = parts[0], parts[1]
        p = Path(img_path)
        if not p.is_absolute():
            p = root / p
        # Windows 下 cv2.imread 不支持非 ASCII 路径，用 imdecode 绕开
        raw = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        if raw is None:
            continue
        img = resize({"image": raw})["image"]
        x = img[np.newaxis, ...].astype("float32")
        out = sess.run(None, {sess.get_inputs()[0].name: x})[0]
        if out.ndim == 3 and out.shape[0] != 1:
            out = np.transpose(out, (1, 0, 2))
        res = post(out)
        text = res[0][0] if isinstance(res[0], (list, tuple)) else res[0]
        total += 1
        correct += int(text == label)
        if total <= 5:
            print(f"  GT={ascii(label)} PRED={ascii(text)}")
    return correct, total


def main() -> int:
    ap = argparse.ArgumentParser(description="Paddle PIR inference -> ONNX")
    ap.add_argument("--model-dir", required=True, help="含 inference.json / .pdiparams 的目录")
    ap.add_argument("--onnx", default="", help="输出 .onnx 路径，默认 <model-dir>/model.onnx")
    ap.add_argument("--opset", type=int, default=13)
    ap.add_argument("--cfg", default="", help="训练 config.yml，提供后做验证集准确率核验")
    ap.add_argument("--val", default="", help="验证集 val.txt")
    ap.add_argument("--root", default="", help="OCR-HC 根目录")
    ap.add_argument("--val-n", type=int, default=60)
    args = ap.parse_args()

    import paddle

    print(f"paddle: {paddle.__version__} | cuda: {paddle.is_compiled_with_cuda()}")
    import paddle2onnx

    print(f"paddle2onnx: {getattr(paddle2onnx, '__version__', '?')}")

    model_dir = Path(args.model_dir)
    onnx_path = Path(args.onnx) if args.onnx else model_dir / "model.onnx"
    if not onnx_path.exists():
        convert(model_dir, onnx_path, opset=args.opset)
    print("ONNX:", onnx_path, onnx_path.stat().st_size, "bytes")

    if args.cfg and args.val and args.root:
        correct, total = validate(
            onnx_path, Path(args.cfg), Path(args.val), Path(args.root), args.val_n
        )
        print(f"ONNX val accuracy: {correct}/{total} = {correct / max(total, 1):.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
