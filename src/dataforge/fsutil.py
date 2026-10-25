"""Small filesystem helpers: atomic writes so a crash never leaves a half-written report."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from dataforge.errors import DataForgeError


def read_text_strict(path: str | Path, error: type[DataForgeError], label: str, shown: str | None = None) -> str:
    """Read a UTF-8 text file, converting any OS-level failure into ``error`` with a clear message.

    Catching only ``FileNotFoundError`` is not enough: an invalid filename on Windows, a directory given
    instead of a file, missing permissions or invalid UTF-8 each raise a different exception type.
    """
    where = shown if shown is not None else str(path)
    try:
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise error(f"{label} not found: {where}") from None
    except UnicodeDecodeError as exc:
        raise error(f"{label} is not valid UTF-8: {where} ({exc.reason})") from exc
    except OSError as exc:
        raise error(f"cannot read {label} {where}: {exc.strerror or exc}") from exc


def atomic_write_text(path: str | Path, text: str) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return target
