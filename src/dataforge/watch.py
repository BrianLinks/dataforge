"""Polling watcher: rerun a dataset's checks whenever its source (or a reference file) changes.

Uses ``(mtime_ns, size)`` as a cheap change signal; the engine's content-hash run ids then make
sure a touched-but-identical file never produces a duplicate run.
"""
from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from dataforge.config import DatasetConfig, ProjectConfig
from dataforge.engine import RunOutcome, run_dataset
from dataforge.notify import Notifier
from dataforge.store import Store

Signature = tuple[int, int, str] | None
FULL_HASH_LIMIT = 8 * 1024 * 1024   # files up to this size are hashed completely on every poll
EDGE_BYTES = 64 * 1024              # larger files: hash the first and last EDGE_BYTES


def signature(path: Path) -> Signature:
    """Cheap change fingerprint: ``(mtime_ns, size, content digest)``.

    Timestamps alone are not enough: filesystems store them at different granularities (NTFS 100 ns,
    FAT 2 s, some network mounts 1 s), so two edits of the same size inside one tick look identical.
    Small files are therefore hashed in full; for files above ``FULL_HASH_LIMIT`` the head and tail are
    hashed, which still catches appended or truncated data (the usual way large files change). An
    in-place edit in the untouched middle of a huge file whose size and mtime do not change would be
    missed; the engine's content-hash run ids remain the source of truth for what actually ran.
    """
    try:
        st = path.stat()
    except OSError:  # missing, or a name the OS rejects (e.g. reserved characters on Windows)
        return None
    digest = hashlib.blake2b(digest_size=8)
    try:
        with open(path, "rb") as handle:
            if st.st_size <= FULL_HASH_LIMIT:
                while chunk := handle.read(1 << 20):
                    digest.update(chunk)
            else:
                digest.update(handle.read(EDGE_BYTES))
                handle.seek(-EDGE_BYTES, 2)
                digest.update(handle.read(EDGE_BYTES))
    except OSError:
        return (st.st_mtime_ns, st.st_size, "unreadable")
    return (st.st_mtime_ns, st.st_size, digest.hexdigest())


def watched_paths(cfg: DatasetConfig) -> list[Path]:
    return [cfg.path, *(Path(r["path"]) for r in cfg.references)]


@dataclass
class WatchEvent:
    cycle: int
    dataset: str
    outcome: RunOutcome


def watch(project: ProjectConfig, store: Store, interval: float = 5.0, cycles: int | None = None,
          sleep: Callable[[float], None] = time.sleep,
          clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
          on_event: Callable[[WatchEvent], None] | None = None,
          run_first: bool = True) -> list[WatchEvent]:
    """Poll for ``cycles`` iterations (forever when ``None``). Returns every event produced."""
    notifier = Notifier(project.notifications, cwd=project.base_dir)
    last: dict[str, tuple[Signature, ...]] = {}
    events: list[WatchEvent] = []
    cycle = 0
    while cycles is None or cycle < cycles:
        cycle += 1
        for cfg in project.datasets:
            sig = tuple(signature(p) for p in watched_paths(cfg))
            previous = last.get(cfg.name)
            last[cfg.name] = sig
            if previous is None and not run_first:
                continue
            if previous == sig:
                continue
            outcome = run_dataset(cfg, store, clock(), project.output_dir, notifier=notifier)
            event = WatchEvent(cycle, cfg.name, outcome)
            events.append(event)
            if on_event:
                on_event(event)
        if cycles is None or cycle < cycles:
            sleep(interval)
    return events
