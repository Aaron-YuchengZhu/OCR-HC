"""Project root discovery and path-safety helpers (T1 §5.4, §8.1)."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .errors import FeedbackError

ROOT_MARKER = Path("production") / "加硬表识别" / "scripts" / "recognize.py"
DEFAULT_STORE_REL = Path("experiments") / "ocr_feedback" / "store"

_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _find_root_upwards(start: Path) -> Path | None:
    p = start.resolve()
    for cand in (p, *p.parents):
        if (cand / ROOT_MARKER).is_file():
            return cand
    return None


def resolve_project_root(root_arg: str | None = None) -> Path:
    """Resolve the OCR-HC project root.

    Order: --root argument, OCR_FEEDBACK_ROOT env, walk up from cwd,
    walk up from this module's location. Must contain the ROOT_MARKER.
    """
    if root_arg:
        cand = Path(root_arg).expanduser().resolve()
        if not (cand / ROOT_MARKER).is_file():
            raise FeedbackError(
                "ROOT_NOT_FOUND",
                f"项目根目录无效（缺少 {ROOT_MARKER.as_posix()}）：{cand}",
                {"root": str(cand), "marker": ROOT_MARKER.as_posix()},
            )
        return cand

    env = os.environ.get("OCR_FEEDBACK_ROOT")
    if env:
        return resolve_project_root(env)

    for start in (Path.cwd(), Path(__file__).resolve().parent):
        found = _find_root_upwards(start)
        if found is not None:
            return found

    raise FeedbackError(
        "ROOT_NOT_FOUND",
        f"未找到项目根（需包含 {ROOT_MARKER.as_posix()}），请用 --root 或 OCR_FEEDBACK_ROOT 指定",
        {"marker": ROOT_MARKER.as_posix()},
    )


def resolve_store_root(project_root: Path, store_arg: str | None = None) -> Path:
    """Resolve the store directory.

    --store > OCR_FEEDBACK_STORE > <project_root>/experiments/ocr_feedback/store.
    A relative --store is resolved against the project root; an absolute one is
    used as-is (it is a runtime location, not a stored evidence path).
    """
    raw = store_arg or os.environ.get("OCR_FEEDBACK_STORE")
    if raw:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = project_root / p
        return p.resolve()
    return (project_root / DEFAULT_STORE_REL).resolve()


def normalize_rel_path(rel, what: str = "path") -> str:
    """Validate and normalise a project-relative POSIX path.

    Absolute paths, drive letters, backslashes and any ``..`` segment are
    rejected with PATH_OUTSIDE_ROOT. Redundant ``.`` / empty segments are dropped.
    """
    if not isinstance(rel, str) or rel.strip() == "":
        raise FeedbackError(
            "PATH_OUTSIDE_ROOT",
            f"{what} 必须是非空的项目相对 POSIX 路径：{rel!r}",
            {"path": rel, "reason": "empty_or_not_string"},
        )
    if "\x00" in rel:
        raise FeedbackError(
            "PATH_OUTSIDE_ROOT",
            f"{what} 含非法 NUL 字符",
            {"path": rel, "reason": "nul"},
        )
    if rel.startswith("/") or rel.startswith("\\") or _DRIVE_RE.match(rel):
        raise FeedbackError(
            "PATH_OUTSIDE_ROOT",
            f"拒绝绝对路径：{rel}",
            {"path": rel, "reason": "absolute"},
        )
    if "\\" in rel:
        raise FeedbackError(
            "PATH_OUTSIDE_ROOT",
            f"路径必须使用 POSIX 分隔符 '/'：{rel}",
            {"path": rel, "reason": "backslash"},
        )
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise FeedbackError(
            "PATH_OUTSIDE_ROOT",
            f"拒绝含 '..' 的路径：{rel}",
            {"path": rel, "reason": "dotdot"},
        )
    if not parts:
        raise FeedbackError(
            "PATH_OUTSIDE_ROOT",
            f"路径为空：{rel!r}",
            {"path": rel, "reason": "empty"},
        )
    return "/".join(parts)


def resolve_under_root(project_root: Path, rel, what: str = "path") -> tuple[str, Path]:
    """Return (normalised relative POSIX path, absolute path under root).

    Does not require the target to exist. A symlink escaping the root is
    rejected with PATH_OUTSIDE_ROOT.
    """
    norm = normalize_rel_path(rel, what)
    root = project_root.resolve()
    abs_path = (root / norm).resolve()
    try:
        abs_path.relative_to(root)
    except ValueError:
        raise FeedbackError(
            "PATH_OUTSIDE_ROOT",
            f"{what} 解析后越出项目根：{rel}",
            {"path": rel, "resolved": str(abs_path), "root": str(root)},
        ) from None
    return norm, abs_path


def resolve_cli_path(project_root: Path, raw: str, what: str, allow_outside: bool = False) -> Path:
    """Resolve a CLI file argument (--evidence/--file/--out/--to/--from).

    Default: must be a safe project-relative path (same rules as stored paths).
    allow_outside=True is for backup/restore/export targets and sources that
    legitimately live outside the repository (absolute paths allowed).
    """
    if allow_outside:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = project_root / p
        return p.resolve()
    _, abs_path = resolve_under_root(project_root, raw, what)
    return abs_path
