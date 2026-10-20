"""Polling watcher: rerun a dataset's checks whenever its source (or a reference file) changes.

Uses ``(mtime_ns, size)`` as a cheap change signal; the engine's content-hash run ids then make
sure a touched-but-identical file never produces a duplicate run.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from dataforge.config import DatasetConfig, ProjectConfig
from dataforge.engine import RunOutcome, run_dataset
from dataforge.notify import Notifier
from dataforge.store import Store

Signature = tuple[int, int] | None


def signature(path: Path) -> Signature:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_mtime_ns, st.st_size)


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
