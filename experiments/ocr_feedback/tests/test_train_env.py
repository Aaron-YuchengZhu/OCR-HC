"""训练解释器与环境解析（train_env）测试。

重点覆盖两件容易踩坑的事：
1. 子进程 PYTHONPATH **不继承**父进程（否则外部工具注入的 sitecustomize 会污染训练解释器）
2. 解释器解析优先级：显式指定 > 当前解释器 > conda 扫描
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

from feedback_engine import train_env


class BuildEnvTest(unittest.TestCase):
    def test_does_not_inherit_pythonpath(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / ".paddle_train_repo"
            repo.mkdir()
            py = Path(sys.executable)

            old = os.environ.get("PYTHONPATH")
            os.environ["PYTHONPATH"] = "/some/foreign/sitecustomize_dir"
            try:
                env = train_env.build_env(root, py)
            finally:
                if old is None:
                    os.environ.pop("PYTHONPATH", None)
                else:
                    os.environ["PYTHONPATH"] = old

            self.assertNotIn("/some/foreign/sitecustomize_dir", env.get("PYTHONPATH", ""))
            self.assertIn(str(repo), env["PYTHONPATH"])

    def test_repo_absent_leaves_pythonpath_clean(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = os.environ.get("PYTHONPATH")
            os.environ["PYTHONPATH"] = "/foreign/dir"
            try:
                env = train_env.build_env(root, Path(sys.executable))
            finally:
                if old is None:
                    os.environ.pop("PYTHONPATH", None)
                else:
                    os.environ["PYTHONPATH"] = old
            self.assertNotIn("PYTHONPATH", env)

    def test_keeps_encoding_flags(self):
        with tempfile.TemporaryDirectory() as td:
            env = train_env.build_env(Path(td), Path(sys.executable))
            self.assertEqual(env.get("PYTHONIOENCODING"), "utf-8")
            self.assertEqual(env.get("FLAGS_call_stack_level"), "2")


class HasGpuPaddleTest(unittest.TestCase):
    def test_detects_dist_info_without_import(self):
        with tempfile.TemporaryDirectory() as td:
            prefix = Path(td)
            sp = prefix / "Lib" / "site-packages"
            (sp / "paddlepaddle_gpu-3.4.0.dist-info").mkdir(parents=True)
            py = prefix / "python.exe"
            py.write_bytes(b"")
            self.assertTrue(train_env.has_gpu_paddle(py))

    def test_cpu_only_is_false(self):
        with tempfile.TemporaryDirectory() as td:
            prefix = Path(td)
            sp = prefix / "Lib" / "site-packages"
            (sp / "paddlepaddle-3.3.1.dist-info").mkdir(parents=True)
            py = prefix / "python.exe"
            py.write_bytes(b"")
            self.assertFalse(train_env.has_gpu_paddle(py))


class ResolveTrainPythonTest(unittest.TestCase):
    def test_explicit_env_wins(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "custom_python.exe"
            target.write_bytes(b"")
            old = os.environ.get(train_env.TRAIN_PY_ENV)
            os.environ[train_env.TRAIN_PY_ENV] = str(target)
            try:
                got = train_env.resolve_train_python(root)
            finally:
                if old is None:
                    os.environ.pop(train_env.TRAIN_PY_ENV, None)
                else:
                    os.environ[train_env.TRAIN_PY_ENV] = old
            self.assertEqual(got.resolve(), target.resolve())

    def test_falls_back_to_current_interpreter(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = os.environ.pop(train_env.TRAIN_PY_ENV, None)
            try:
                # 当前解释器若无 GPU paddle，解析结果至少要是一个存在的解释器
                got = train_env.resolve_train_python(root)
            finally:
                if old is not None:
                    os.environ[train_env.TRAIN_PY_ENV] = old
            self.assertTrue(got.is_file())


class NvidiaDllDirsTest(unittest.TestCase):
    def test_finds_conda_style_layout(self):
        with tempfile.TemporaryDirectory() as td:
            prefix = Path(td)
            for name in ("cublas", "cudnn"):
                (prefix / "Lib" / "site-packages" / "nvidia" / name / "bin").mkdir(parents=True)
            py = prefix / "python.exe"
            py.write_bytes(b"")
            dirs = train_env.nvidia_dll_dirs(py)
            self.assertEqual(len(dirs), 2)
            self.assertTrue(all(d.endswith("bin") for d in dirs))

    def test_finds_legacy_target_layout(self):
        with tempfile.TemporaryDirectory() as td:
            prefix = Path(td)
            (prefix / "nvidia" / "cublas" / "bin").mkdir(parents=True)
            py = prefix / "python.exe"
            py.write_bytes(b"")
            self.assertEqual(len(train_env.nvidia_dll_dirs(py)), 1)

    def test_empty_when_absent(self):
        with tempfile.TemporaryDirectory() as td:
            prefix = Path(td)
            py = prefix / "python.exe"
            py.write_bytes(b"")
            self.assertEqual(train_env.nvidia_dll_dirs(py), [])


if __name__ == "__main__":
    unittest.main()
