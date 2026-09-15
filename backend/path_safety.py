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


def _absolute(path: Path) -> Path:
    try:
        return Path(os.path.abspath(path))
    except (OSError, TypeError, ValueError) as exc:
        raise PathSafetyError("path cannot be normalized") from exc


def _assert_no_reparse(path: Path) -> None:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        if is_reparse_point(current):
            raise PathSafetyError("path contains a reparse point")


def assert_contained_without_reparse(root: Path, path: Path) -> Path:
    raw_root = _absolute(root)
    candidate = _absolute(path)
    _assert_no_reparse(raw_root)
    try:
        candidate.relative_to(raw_root)
    except ValueError as exc:
        raise PathSafetyError("path is outside the expected root") from exc
    _assert_no_reparse(candidate)

    try:
        resolved_root = raw_root.resolve(strict=False)
        resolved = candidate.resolve(strict=False)
    except (OSError, ValueError) as exc:
        raise PathSafetyError("path cannot be resolved") from exc
    if not resolved.is_relative_to(resolved_root):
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
