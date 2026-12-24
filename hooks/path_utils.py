"""Cross-platform path comparison helpers used by execution and Fix guards.

The workflow stores paths produced by the host platform.  Comparisons must
also accept Git Bash spellings and Windows paths whose separators or drive
letter casing differ from the stored value.  This module deliberately keeps
POSIX case sensitivity unless the real filesystem proves two paths are the
same object.
"""

from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path
from typing import Any


_DRIVE_ABSOLUTE = re.compile(r"^[A-Za-z]:/")
_DRIVE_RELATIVE = re.compile(r"^[A-Za-z]:(?!/)")
_GIT_BASH_DRIVE = re.compile(r"^/([A-Za-z])(?:/|$)")
_UNC = re.compile(r"^//[^/]+/[^/]+(?:/|$)")


def _text(value: Any) -> str:
    if isinstance(value, (str, os.PathLike)):
        try:
            return os.fsdecode(os.fspath(value)).strip().strip('"').strip("'")
        except (TypeError, ValueError):
            return ""
    return ""


def _windows_style(path: str) -> bool:
    return bool(_DRIVE_ABSOLUTE.match(path) or _DRIVE_RELATIVE.match(path) or _UNC.match(path))


def _normalize_windows(path: str) -> str:
    if _DRIVE_ABSOLUTE.match(path):
        drive = path[0].lower() + ":"
        tail = path[2:]
        normalized = posixpath.normpath("/" + tail)
        if normalized in {"/", "."}:
            return drive + "/"
        return drive + "/" + normalized.lstrip("/")
    if _DRIVE_RELATIVE.match(path):
        return path[0].lower() + ":" + posixpath.normpath(path[2:])
    normalized = posixpath.normpath(path)
    return normalized.casefold()


def normalize_path(value: Any) -> str:
    """Return a stable comparison spelling without changing path identity."""

    raw = _text(value)
    if not raw:
        return ""
    path = raw.replace("\\", "/")
    git_bash = _GIT_BASH_DRIVE.match(path)
    if git_bash:
        suffix = path[3:]
        path = f"{git_bash.group(1).lower()}:/{suffix}"
    if _windows_style(path):
        normalized = _normalize_windows(path)
        if os.name == "nt" and _DRIVE_ABSOLUTE.match(normalized):
            try:
                normalized = Path(normalized).resolve(strict=False).as_posix().replace("\\", "/")
                if _DRIVE_ABSOLUTE.match(normalized):
                    normalized = _normalize_windows(normalized)
            except (OSError, ValueError, RuntimeError):
                pass
        return normalized.casefold()
    normalized = posixpath.normpath(path)
    if normalized.startswith("/"):
        try:
            normalized = Path(normalized).resolve(strict=False).as_posix()
        except (OSError, ValueError, RuntimeError):
            pass
    return normalized.casefold() if os.name == "nt" else normalized


def absolute_path(value: Any) -> bool:
    path = normalize_path(value)
    return bool(path.startswith("/") or _DRIVE_ABSOLUTE.match(path) or _UNC.match(path))


def resolve_path(raw: Any, base: Any = "") -> str:
    """Resolve a path against an explicit base using comparison semantics."""

    value = normalize_path(raw)
    if not value or absolute_path(value):
        return value
    directory = normalize_path(base)
    if not directory:
        return value
    return normalize_path(posixpath.join(directory, value))


def _local_path(value: str) -> Path | None:
    if not value:
        return None
    if _windows_style(value) and os.name != "nt":
        return None
    if not value.startswith("/") and os.name != "nt":
        return None
    try:
        return Path(value)
    except (OSError, ValueError, RuntimeError):
        return None


def same_path(left: Any, right: Any) -> bool:
    """Compare path identity, using samefile only for existing local paths."""

    first = normalize_path(left)
    second = normalize_path(right)
    if not first or not second:
        return False
    if first == second:
        return True
    first_path = _local_path(first)
    second_path = _local_path(second)
    if first_path is None or second_path is None:
        return False
    try:
        if not first_path.exists() or not second_path.exists():
            return False
        return first_path.samefile(second_path)
    except (OSError, ValueError, RuntimeError):
        return False


def path_within(path: Any, root: Any) -> bool:
    """Return whether path is root or a descendant of root."""

    candidate = normalize_path(path)
    base = normalize_path(root)
    if not candidate or not base:
        return False
    if candidate == base:
        return True
    if base == "/":
        return candidate.startswith("/")
    prefix = base.rstrip("/")
    if candidate.startswith(prefix + "/"):
        return True

    # A case-insensitive POSIX filesystem can preserve a spelling that does
    # not compare lexically.  Use samefile only where both paths are local and
    # existing, and check every candidate ancestor for a real root identity.
    candidate_path = _local_path(candidate)
    root_path = _local_path(base)
    if candidate_path is None or root_path is None:
        return False
    try:
        if not root_path.exists():
            return False
        for ancestor in (candidate_path, *candidate_path.parents):
            if ancestor.exists() and ancestor.samefile(root_path):
                return True
    except (OSError, ValueError, RuntimeError):
        return False
    return False


def resolve_local_path(raw: Any, base: Any = "") -> Path | None:
    """Resolve a path for filesystem checks when its spelling is local here."""

    value = resolve_path(raw, base)
    local = _local_path(value)
    if local is None:
        return None
    try:
        return local.resolve(strict=False)
    except (OSError, ValueError, RuntimeError):
        return None


def relative_path(path: Any, root: Any) -> str | None:
    """Return a POSIX relative path when path is within root."""

    if not path_within(path, root):
        return None
    local_path = resolve_local_path(path)
    local_root = resolve_local_path(root)
    if local_path is not None and local_root is not None:
        try:
            return local_path.relative_to(local_root).as_posix()
        except (ValueError, OSError, RuntimeError):
            pass
    candidate = normalize_path(path)
    base = normalize_path(root).rstrip("/")
    if candidate == base:
        return ""
    return candidate[len(base) + 1:]
