from __future__ import annotations

import os
import stat
from pathlib import Path


class PathSafetyError(RuntimeError):
    pass


def is_reparse_point(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if path.is_symlink():
        return True
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def assert_contained_without_reparse(root: Path, path: Path) -> Path:
    root = root.resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = Path(os.path.abspath(candidate))
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise PathSafetyError("path is outside the expected root") from exc

    current = root
    if is_reparse_point(current):
        raise PathSafetyError("root is a reparse point")
    for part in candidate.relative_to(root).parts:
        current = current / part
        if current.exists() or current.is_symlink():
            if is_reparse_point(current):
                raise PathSafetyError("path contains a reparse point")

    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, ValueError) as exc:
        raise PathSafetyError("path cannot be resolved") from exc
    if not resolved.is_relative_to(root):
        raise PathSafetyError("path resolves outside the expected root")
    return candidate


def ensure_directory(root: Path, directory: Path, create: bool = False) -> Path:
    safe = assert_contained_without_reparse(root, directory)
    if create:
        safe.mkdir(parents=True, exist_ok=True)
        safe = assert_contained_without_reparse(root, safe)
    if not safe.is_dir():
        raise PathSafetyError("directory is unavailable")
    return safe


def ensure_file_target(root: Path, target: Path) -> Path:
    safe = assert_contained_without_reparse(root, target)
    ensure_directory(root, safe.parent)
    if safe.exists() and (not safe.is_file() or is_reparse_point(safe)):
        raise PathSafetyError("file target is unsafe")
    return safe
