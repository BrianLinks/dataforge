"""Notification hooks: append events to a JSONL file or hand them to a local command.

Commands are given as an argv list and run **without a shell**, with the event as JSON on
stdin and a hard timeout. A failing hook is recorded and reported, never raised: monitoring
must not be broken by its own alerting.
"""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dataforge.errors import ConfigError
from dataforge.ingest import safe_path

EVENT_TYPES = ("issue_opened", "issue_resolved", "run_failed")
COMMAND_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class Event:
    type: str
    dataset: str
    run_id: str
    at: str
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "dataset": self.dataset, "run_id": self.run_id, "at": self.at,
                "data": self.data}


@dataclass(frozen=True)
class Sink:
    on: frozenset[str]
    file: Path | None = None
    command: tuple[str, ...] | None = None


def parse_notifications(raw: Any, base: Path) -> tuple[Sink, ...]:
    if not isinstance(raw, list):
        raise ConfigError("config.notifications: expected a list")
    sinks = []
    for i, item in enumerate(raw):
        where = f"config.notifications[{i}]"
        if not isinstance(item, dict) or set(item) - {"on", "file", "command"}:
            raise ConfigError(f"{where}: allowed keys are on, file, command")
        on = item.get("on", list(EVENT_TYPES))
        if (not isinstance(on, list) or not on or not all(isinstance(x, str) for x in on)
                or not set(on) <= set(EVENT_TYPES)):
            raise ConfigError(f"{where}.on: choose from {list(EVENT_TYPES)}")
        if ("file" in item) == ("command" in item):
            raise ConfigError(f"{where}: give exactly one of 'file' or 'command'")
        if "file" in item:
            if not isinstance(item["file"], str) or not item["file"]:
                raise ConfigError(f"{where}.file: expected a path string")
            sinks.append(Sink(frozenset(on), file=safe_path(base, item["file"])))
        else:
            cmd = item["command"]
            if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) and c for c in cmd):
                raise ConfigError(f"{where}.command: expected a non-empty argv list of strings "
                                  "(a single shell string is not accepted)")
            sinks.append(Sink(frozenset(on), command=tuple(cmd)))
    return tuple(sinks)


class Notifier:
    def __init__(self, sinks: tuple[Sink, ...] = (), timeout: float = COMMAND_TIMEOUT_SECONDS,
                 cwd: Path | None = None) -> None:
        self.sinks = sinks
        self.timeout = timeout
        self.cwd = cwd
        self.errors: list[str] = []

    def emit(self, events: list[Event]) -> list[str]:
        """Deliver events; return error messages for any sink that failed."""
        problems: list[str] = []
        for event in events:
            line = json.dumps(event.to_dict(), sort_keys=True, default=str)
            for sink in self.sinks:
                if event.type not in sink.on:
                    continue
                try:
                    if sink.file is not None:
                        self._append(sink.file, line)
                    else:
                        self._run(sink.command or (), line)
                except Exception as exc:  # hooks must never take the run down
                    problems.append(f"{event.type} -> {sink.file or sink.command}: {exc}")
        self.errors.extend(problems)
        return problems

    @staticmethod
    def _append(path: Path, line: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")  # one write per line keeps concurrent appends intact

    def _run(self, argv: tuple[str, ...], payload: str) -> None:
        proc = subprocess.run(list(argv), input=payload, text=True, capture_output=True,
                              timeout=self.timeout, cwd=self.cwd, shell=False, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"exit {proc.returncode}: {proc.stderr.strip()[:200]}")
