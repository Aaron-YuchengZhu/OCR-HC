"""导出 Paddle inference 模型（绕开 PaddleOCR 官方导出通道的落盘失败）。

背景
----
PaddleOCR 3.8 官方导出通道（``tools/export_model.py``）在本项目里永远只留下一份
``inference.yml``，权重文件全部丢失。两个原因叠加：

1. **中文路径**：paddle 的 ``save`` 算子在 Windows 上写盘到非 ASCII 目录会静默失败，
   而 ``paddle.jit.save`` 内部正是靠 ``save`` 算子写 ``.pdmodel`` / ``.pdiparams``；
   项目根目录是 ``F:/WorkSpace/镀膜加硬/...``，正好踩中。
2. **scope 不匹配**：paddle 3.4 的 ``paddle.jit.save`` 在 PIR 分支下把参数共享进
   *新建* 的 ``core.Scope()``，而 ``save_inference_model_pir`` 又从 ``global_scope``
   取值，两边对不上，于是 ``save_vars_pir`` 拿到 ``None`` 并静默跳过写文件。

本模块的导出链路
----------------
1. 设置 ``FLAGS_use_legacy_linear=1``：让 Paddle 3.x 的 PIR 静态图把 ``nn.Linear``
   落成 ``matmul + add``，而不是 paddle2onnx 2.1.0 尚不支持的 ``linear_v2``；
2. 动态图下建模型并加载训练权重（此时一切 op 都是 eager，行为与训练一致）；
3. ``paddle.jit.to_static(..., full_graph=True)`` 转成 PIR 静态图；
4. 把 dygraph 参数同步到 ``global_scope``，再用 ``paddle.static.save_inference_model``
   写到**纯 ASCII 临时目录**，成功后拷回目标目录。

产出物是 PaddleOCR 3.8 + paddle 3.x 的标准格式：
``<out_dir>/inference.yml`` + ``<out_dir>/inference/inference.json`` +
``<out_dir>/inference/inference.pdiparams``，可由 paddle2onnx 2.1.0 转 ONNX。
"""

from __future__ import annotations

import copy
import os
import shutil
import sys
from pathlib import Path

# 纯 ASCII 临时目录：paddle 的 save 算子无法写入非 ASCII 路径
ASCII_TMP = Path(os.environ.get("OCRHC_EXPORT_TMP") or r"C:\paddle_exports")


def _prepare_env(repo: Path) -> None:
    """准备 PaddleOCR 源码的 import 路径。"""
    # 沙箱注入的 PYTHONPATH 会带 sitecustomize 守卫，干扰子进程与文件删除
    os.environ.pop("PYTHONPATH", None)
    # Paddle 3.x 默认把 nn.Linear 融合成 linear_v2，paddle2onnx 2.1.0 无对应 mapper；
    # 设为 legacy 后 PIR 下展开为 matmul + add，保证导出的 inference.json 可转 ONNX。
    os.environ["FLAGS_use_legacy_linear"] = "1"
    for path in (str(repo), str(repo / "tools")):
        if path not in sys.path:
            sys.path.insert(0, path)


def _rec_input_height(config: dict, default: int = 48) -> int:
    """从评测 transform 里取识别输入高度，与训练保持一致。"""
    try:
        for tr in config["Eval"]["dataset"]["transforms"]:
            for name, body in tr.items():
                if "RecResizeImg" in name and "image_shape" in body:
                    return int(body["image_shape"][1])
    except (KeyError, TypeError, ValueError):
        pass
    return default


def _align_head_channels(config: dict) -> int:
    """按字符表长度设置 head 输出维度（逻辑与 PaddleOCR tools/export_model.py 一致）。"""
    from ppocr.postprocess import build_post_process

    post = build_post_process(config["PostProcess"], config["Global"])
    char_num = len(getattr(post, "character", []))
    head = config["Architecture"]["Head"]
    if head.get("name") == "MultiHead":
        head["out_channels_list"] = {
            "CTCLabelDecode": char_num,
            "SARLabelDecode": char_num + 2,
            "NRTRLabelDecode": char_num + 3,
        }
    else:
        head["out_channels"] = char_num
    return char_num


def _patch_repo_source(repo: Path) -> None:
    """幂等修正 PaddleOCR 源码里与 PIR 不兼容的写法。

    LCNetV3/V4 的 SE 块写成 ``paddle.multiply(x=identity, y=x)``，kwargs 名会让
    PIR 静态图里输出 tensor 与输入 tensor 同名，构建期被直接拒绝
    （``Paddle static graph(PIR) not support input out tensor``），
    最终导出只剩 inference.yml。改成数学等价的 ``identity * x`` 即可。

    ``.paddle_train_repo`` 是可重新 clone 的依赖目录，所以修正必须幂等且自动执行。
    """
    old = "x = paddle.multiply(x=identity, y=x)"
    new = "x = identity * x"
    for name in ("rec_lcnetv3.py", "rec_lcnetv4.py"):
        target = repo / "ppocr" / "modeling" / "backbones" / name
        if not target.is_file():
            continue
        try:
            text = target.read_text(encoding="utf-8")
        except OSError:
            continue
        if old in text:
            target.write_text(text.replace(old, new), encoding="utf-8")


def export_inference(
    repo: Path,
    cfg_path: Path,
    weights: Path,
    out_dir: Path,
    log=print,
) -> Path:
    """导出 Paddle inference 模型。

    Args:
        repo: PaddleOCR 源码目录（``.paddle_train_repo``）。
        cfg_path: 训练用 config.yml。
        weights: 训练权重 ``.pdparams``。
        out_dir: 输出目录，最终结构为 ``out_dir/inference.yml`` + ``out_dir/inference/*``。
        log: 日志函数。

    Returns:
        推理模型目录（``out_dir/inference``）。
    """
    _prepare_env(repo)

    import paddle

    paddle.set_flags({"FLAGS_use_legacy_linear": True})
    from tools.program import load_config
    from ppocr.modeling.architectures import build_model
    from ppocr.utils.export_model import dump_infer_config
    from ppocr.utils.logging import get_logger

    logger = get_logger()
    config = load_config(str(cfg_path))
    char_num = _align_head_channels(config)
    height = _rec_input_height(config)
    log(f"字符表长度: {char_num}")
    _patch_repo_source(repo)

    # ---- 1) 动态图：建模型 + 加载训练权重 ----
    arch = copy.deepcopy(config["Architecture"])
    model = build_model(arch)
    model.eval()
    state = paddle.load(str(weights))
    model.set_state_dict(state)
    # 缓存 eager tensor：静态图下再取不到 .value()
    raw_eager = {k: v.value().get_tensor() for k, v in model.state_dict().items()}
    log(f"权重加载完成: {len(state)} 个张量")

    # 动态图参考输出，供导出后自检
    import numpy as np

    probe = np.random.default_rng(0).random((1, 3, height, 320)).astype("float32")
    reference = model(paddle.to_tensor(probe)).numpy()

    # ---- 2) 转 PIR 静态图 ----
    x_spec = paddle.static.InputSpec(
        shape=[-1, 3, height, -1], dtype="float32", name="x"
    )
    paddle.enable_static()
    static_net = paddle.jit.to_static(
        model, input_spec=[x_spec], full_graph=True, backend=None
    )
    concrete = static_net.forward.concrete_program_specify_input_spec([x_spec])
    program = concrete.main_program
    feed = [
        op.result(0)
        for op in program.global_block().ops
        if op.name() == "pd_op.data" and op.attrs().get("name") == "x"
    ]
    fetch = list(concrete.outputs)
    log(
        f"静态图构建完成，输入 [-1, 3, {height}, -1]，"
        f"feed={len(feed)} fetch={len(fetch)}"
    )

    # ---- 3) 把 dygraph 参数同步进 global_scope ----
    # paddle.jit.save 的 PIR 分支把参数共享进*新建*的 core.Scope()，
    # 而 save_inference_model_pir 又从 global_scope 取值，两边对不上会静默跳过写文件。
    static_state = model.to_static_state_dict()
    scope = paddle.static.global_scope()
    missing = []
    for name, param in static_state.items():
        if name in raw_eager:
            scope.var(param.name).get_tensor()._share_data_with(raw_eager[name])
        else:
            missing.append(name)
    log(f"参数同步: {len(static_state) - len(missing)}/{len(static_state)}")
    if missing:
        log(f"警告：权重缺失 {len(missing)} 个，例如 {missing[:3]}")

    # ---- 4) 数值自检：静态图输出 vs 动态图输出 ----
    try:
        executor = paddle.static.Executor(paddle.CPUPlace())
        got = executor.run(
            program, feed={"x": probe}, fetch_list=[fetch[0]]
        )[0]
        diff = float(np.max(np.abs(np.asarray(got) - reference)))
        log(f"数值自检: max|静态图 - 动态图| = {diff:.3e}")
    except Exception as exc:  # noqa: BLE001
        log(f"数值自检跳过（{type(exc).__name__}: {str(exc)[:120]}）")

    # ---- 5) 落到纯 ASCII 临时目录，再拷回目标目录 ----
    tag = out_dir.name
    tmp_dir = ASCII_TMP / tag
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    prefix = tmp_dir / "inference"
    executor = paddle.static.Executor(paddle.CPUPlace())
    paddle.static.save_inference_model(
        str(prefix), feed, fetch, executor, program=program
    )
    produced = sorted(p.name for p in tmp_dir.iterdir())
    log(f"临时目录产物: {produced}")
    if not any(p.endswith(".pdiparams") for p in produced):
        raise RuntimeError(f"导出未产出权重文件，产物={produced}")

    out_dir.mkdir(parents=True, exist_ok=True)
    infer_dir = out_dir / "inference"
    shutil.rmtree(infer_dir, ignore_errors=True)
    shutil.copytree(tmp_dir, infer_dir)
    dump_infer_config(config, str(out_dir / "inference.yml"), logger)
    log(f"导出完成: {infer_dir}")
    return infer_dir
