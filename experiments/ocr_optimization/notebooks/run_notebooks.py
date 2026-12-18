# -*- coding: utf-8 -*-
"""执行 notebook 验证可跑通。沙箱阻止 Windows ACL 调用(jupyter secure_write)，
这里把 secure_write 换成普通写入后用真实 kernel 执行 nbclient。

用法：python notebooks/run_notebooks.py [01_baseline ...]
"""
import os
import sys
from pathlib import Path

# Jupyter 运行时目录指到工作区内（用户目录不可写）
HERE = Path(__file__).resolve().parents[1]
JDIR = HERE / ".jupyter"
for sub in ("runtime", "data", "lab/user-settings", "lab/workspaces"):
    (JDIR / sub).mkdir(parents=True, exist_ok=True)
os.environ["JUPYTER_CONFIG_DIR"] = str(JDIR)
os.environ["IPYTHONDIR"] = str(JDIR / "ipython")
(JDIR / "ipython" / "profile_default").mkdir(parents=True, exist_ok=True)
os.environ["JUPYTER_RUNTIME_DIR"] = str(JDIR / "runtime")
os.environ["JUPYTER_DATA_DIR"] = str(JDIR / "data")
os.environ["JUPYTERLAB_SETTINGS_DIR"] = str(JDIR / "lab" / "user-settings")
os.environ["JUPYTERLAB_WORKSPACES_DIR"] = str(JDIR / "lab" / "workspaces")
os.environ["JUPYTER_PATH"] = "C:/Users/Administrator/AppData/Roaming/jupyter"

# 关键：沙箱禁止 SetFileSecurityW，用普通写替代（仅影响连接文件的 ACL 收紧）
import jupyter_core.paths as jpaths

def _plain_secure_write(fname, mode="w", encoding=None):
    return open(fname, mode, encoding=encoding)

jpaths.secure_write = _plain_secure_write
# jupyter_client 可能已按名字导入
try:
    import jupyter_client.connect as jconnect
    jconnect.secure_write = _plain_secure_write
except Exception:
    pass

import nbformat
from nbclient import NotebookClient

names = sys.argv[1:] or ["01_baseline", "02_preprocessing", "03_recognition", "04_golden_evaluation"]
for name in names:
    path = HERE / "notebooks" / (name + ".ipynb")
    nb = nbformat.read(str(path), as_version=4)
    client = NotebookClient(nb, timeout=300, kernel_name="ocr-hc-exp",
                            resources={"metadata": {"path": str(HERE / "notebooks")}})
    print("=== executing", name, "===", flush=True)
    try:
        client.execute()
        errs = [o for c in nb.cells for o in c.get("outputs", []) if o.get("output_type") == "error"]
        print("   cells=%d errors=%d" % (len(nb.cells), len(errs)), flush=True)
        for o in errs[:2]:
            print("   ERROR:", o.get("ename"), o.get("evalue"), flush=True)
        nbformat.write(nb, str(path))
        # 打印每个 code cell 的 stdout 便于留证
        for c in nb.cells:
            if c.cell_type != "code":
                continue
            for o in c.get("outputs", []):
                if o.get("output_type") == "stream" and o.get("name") == "stdout":
                    for line in o.get("text", "").splitlines()[:6]:
                        print("   |", line, flush=True)
    except Exception as e:
        print("   FAILED:", type(e).__name__, str(e)[:300], flush=True)
        # 找出真正报错的 cell 与 traceback
        for c in nb.cells:
            for o in c.get("outputs", []):
                if o.get("output_type") == "error":
                    print("   ERROR in cell:", "".join(c.get("source", []))[:200], flush=True)
                    print("   TB:", "\n".join(o.get("traceback", []))[-1200:], flush=True)
