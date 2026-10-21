"""Path hardening: resolve user-supplied paths against a base directory."""
from __future__ import annotations

import hashlib
from pathlib import Path

from dataforge.errors import PathSecurityError


def safe_path(base: str | Path, candidate: str | Path) -> Path:
    """Resolve ``candidate`` under ``base``; reject escapes via ``..`` or symlinks."""
    root = Path(base).resolve()
    try:
        target = (root / candidate).resolve()
    except (ValueError, TypeError, OSError) as exc:  # e.g. embedded NUL, non-path object
        raise PathSecurityError(f"invalid path {str(candidate)[:60]!r}: {exc}") from exc
    if target != root and root not in target.parents:
        raise PathSecurityError(f"path {str(candidate)!r} escapes base directory {str(root)!r}")
    return target


def file_sha256(path: str | Path, block: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(block):
            digest.update(chunk)
    return digest.hexdigest()
