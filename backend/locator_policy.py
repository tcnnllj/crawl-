"""Secret-free persisted locators resolved only inside an already owned directory.

The opaque parent digest is a scope identifier, never permission to read a
directory. Credential-bearing filenames are deliberately unresolvable after
restart; their external files are left untouched.
"""
from __future__ import annotations

import os
import re
from hashlib import sha256
from pathlib import Path

from .path_safety import PathSafetyError, ensure_file_target
from .redactor import is_sensitive_key, redact_text

_PREFIX = "locator-v1"
_ASSIGNMENT = re.compile(r"([A-Za-z_][\w-]*)(?:\[\])?\s*[=:]")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def _digest(text: str) -> str:
    digest = sha256()
    for start in range(0, len(text), 4096):
        digest.update(text[start:start + 4096].encode("utf-8"))
    return digest.hexdigest()


def _parent_id(directory: Path) -> str:
    return _digest(os.path.normcase(os.path.abspath(directory)))


def _safe_leaf(name: str) -> bool:
    if not name or name in {".", ".."} or len(name) > 255:
        return False
    if any(char in name for char in "/\\\0"):
        return False
    # Reuse the credential lexer for quoted and key[] assignment syntaxes.
    if redact_text(name) != name:
        return False
    # Crawl prefixes can precede an assignment: search_contents_auth=...
    # Check complete suffix keys, retaining benign tokenCount/status fields.
    for match in _ASSIGNMENT.finditer(name):
        parts = re.split(r"[_-]", match.group(1))
        if any(is_sensitive_key("_".join(parts[index:])) for index in range(len(parts))):
            return False
    return True


class LocatorPersistencePolicy:
    @staticmethod
    def persist(value: str | Path | None) -> str | None:
        if value is None:
            return None
        text = str(value)
        parts = text.replace("\\", "/").split("/")
        if parts[0] == _PREFIX:
            if len(parts) == 3 and _DIGEST.fullmatch(parts[2]) and parts[1] == "blocked":
                return "/".join(parts)
            if len(parts) == 3 and _DIGEST.fullmatch(parts[1]) and _safe_leaf(parts[2]):
                return "/".join(parts)
            return f"{_PREFIX}/blocked/{_digest(text)}"
        path = Path(text)
        if len(text) > 32768 or not _safe_leaf(path.name):
            return f"{_PREFIX}/blocked/{_digest(text)}"
        return f"{_PREFIX}/{_parent_id(path.parent)}/{path.name}"

    @staticmethod
    def blocked(value: str | Path) -> bool:
        return str(value).replace("\\", "/").startswith(f"{_PREFIX}/blocked/")

    @staticmethod
    def resolve(value: str | Path, directory: Path) -> Path:
        text = str(value).replace("\\", "/")
        if text.startswith(f"{_PREFIX}/"):
            parts = text.split("/")
            if (len(parts) != 3 or parts[1] != _parent_id(directory)
                    or not _safe_leaf(parts[2])):
                raise PathSafetyError("source locator is unavailable in this owned directory")
            return ensure_file_target(directory, directory / parts[2])
        # Newly discovered files have not been reloaded from SQLite yet.
        # Apply the same admission policy before any actual read.
        if LocatorPersistencePolicy.blocked(LocatorPersistencePolicy.persist(value) or ""):
            raise PathSafetyError("source locator contains credential-like data")
        return ensure_file_target(directory, Path(value))
