"""Pipeline execution: dry-run, idempotent runs, atomic output and crash-safe resume.

Output is written to ``<out>.partial`` and promoted with ``os.replace`` only after the whole
input has been processed, so readers never see a half-written result. After every chunk the
byte offset and number of consumed input records are checkpointed; a rerun after a crash
replays the already-consumed prefix through the steps (rebuilding stateful steps such as
``dedupe``) without rewriting it, truncates the partial file to the checkpoint and carries on.
"""
from __future__ import annotations

import csv
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dataforge.errors import PipelineError
from dataforge.fsutil import atomic_write_text
from dataforge.ingest import Row, chunked, file_sha256, open_source
from dataforge.pipeline.steps import Step, StepStats, build_step
from dataforge.store import stable_hash

PIPELINE_KEYS = {"name", "steps"}


@dataclass
class Pipeline:
    name: str
    steps: list[Step]

    def output_columns(self, columns: list[str]) -> list[str]:
        for step in self.steps:
            columns = step.output_columns(columns)
        return columns

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        current: dict[str, Any] | None = row
        for step in self.steps:
            current = step.run(current)  # type: ignore[arg-type]
            if current is None:
                return None
        return current

    def reset_stats(self) -> None:
        for s in self.steps:
            s.stats = StepStats(s.stats.name)

    def stats(self) -> list[StepStats]:
        return [s.stats for s in self.steps]


def parse_pipeline(raw: Any) -> Pipeline:
    if not isinstance(raw, dict):
        raise PipelineError("pipeline: expected an object")
    unknown = set(raw) - PIPELINE_KEYS
    if unknown:
        raise PipelineError(f"pipeline: unknown keys {sorted(unknown)}")
    steps = raw.get("steps")
    if not isinstance(steps, list) or not steps:
        raise PipelineError("pipeline.steps: must be a non-empty list")
    return Pipeline(str(raw.get("name", "pipeline")), [build_step(s) for s in steps])


def load_pipeline(path: str | Path) -> Pipeline:
    try:
        return parse_pipeline(json.loads(Path(path).read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise PipelineError(f"pipeline file not found: {path}") from None
    except json.JSONDecodeError as exc:
        raise PipelineError(f"{path}: invalid JSON ({exc})") from exc


@dataclass
class TransformResult:
    status: str  # written | skipped | dry_run
    rows_in: int = 0
    rows_out: int = 0
    rows_quarantined: int = 0
    resumed_from: int = 0
    steps: list[StepStats] = field(default_factory=list)
    preview: list[dict[str, Any]] = field(default_factory=list)
    output: Path | None = None


def _cell(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, sort_keys=True)
    return v.isoformat() if hasattr(v, "isoformat") else v


def dry_run(pipeline: Pipeline, source_path: str | Path, sample: int = 1000, preview: int = 10) -> TransformResult:
    src = open_source(source_path)
    pipeline.reset_stats()
    res = TransformResult("dry_run")
    for row in src.rows():
        if res.rows_in >= sample:
            break
        res.rows_in += 1
        out = pipeline.apply(dict(row.data))
        if out is not None:
            res.rows_out += 1
            if len(res.preview) < preview:
                res.preview.append(out)
    res.rows_quarantined = src.rows_quarantined
    res.steps = pipeline.stats()
    return res


def run_pipeline(pipeline: Pipeline, source_path: str | Path, out_path: str | Path,
                 chunk_size: int = 5000, on_chunk: Callable[[int], None] | None = None) -> TransformResult:
    out = Path(out_path)
    src = open_source(source_path)
    fingerprint = stable_hash({"input": file_sha256(source_path), "steps": [s.spec for s in pipeline.steps]})
    manifest = out.with_name(out.name + ".manifest.json")
    if out.exists() and manifest.exists():
        prior = json.loads(manifest.read_text(encoding="utf-8"))
        if prior.get("fingerprint") == fingerprint:
            return TransformResult("skipped", prior["rows_in"], prior["rows_out"], output=out)
    is_csv = src.format == "csv"
    partial = out.with_name(out.name + ".partial")
    progress = out.with_name(out.name + ".progress.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    pipeline.reset_stats()

    skip = rows_out = offset = 0  # records already persisted by a previous, interrupted run
    if partial.exists() and progress.exists():
        saved = json.loads(progress.read_text(encoding="utf-8"))
        if saved.get("fingerprint") == fingerprint:
            skip, rows_out, offset = saved["position"], saved["rows_out"], saved["offset"]
    if skip == 0:
        partial.unlink(missing_ok=True)
        progress.unlink(missing_ok=True)
        rows_out = offset = 0

    position = 0  # records (valid or quarantined) consumed so far
    writer: Any = None
    columns: list[str] | None = None
    with open(partial, "r+b" if skip else "wb") as raw:
        if skip:
            raw.truncate(offset)
            raw.seek(offset)
        handle = _TextWriter(raw)
        for batch in chunked(src.records(), chunk_size):
            for rec in batch:
                position += 1
                if not isinstance(rec, Row):
                    continue
                result = pipeline.apply(dict(rec.data))  # replayed rows rebuild stateful steps
                if position <= skip:
                    continue
                if is_csv and writer is None:
                    columns = pipeline.output_columns(src.columns)
                    writer = csv.writer(handle, lineterminator="\n")
                    if skip == 0:
                        writer.writerow(columns)
                if result is None:
                    continue
                if is_csv:
                    assert columns is not None
                    writer.writerow([_cell(result.get(c)) for c in columns])
                else:
                    handle.write(json.dumps(result, sort_keys=True, default=_cell) + "\n")
                rows_out += 1
            if position > skip:
                handle.flush()
                os.fsync(raw.fileno())
                atomic_write_text(progress, json.dumps({
                    "fingerprint": fingerprint, "position": position, "rows_out": rows_out,
                    "offset": raw.tell()}))
            if on_chunk:
                on_chunk(position)
        if is_csv and writer is None:  # nothing survived (or empty): still emit a header
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(pipeline.output_columns(src.columns))
        handle.flush()
        os.fsync(raw.fileno())
    os.replace(partial, out)
    atomic_write_text(manifest, json.dumps({"fingerprint": fingerprint, "rows_in": src.rows_read,
                                            "rows_out": rows_out}, sort_keys=True))
    progress.unlink(missing_ok=True)
    return TransformResult("written", src.rows_read, rows_out, src.rows_quarantined, skip,
                           pipeline.stats(), output=out)


class _TextWriter:
    """Minimal text adapter over a binary file so byte offsets stay exact for checkpoints."""

    def __init__(self, raw: Any) -> None:
        self.raw = raw

    def write(self, text: str) -> int:
        data = text.encode("utf-8")
        self.raw.write(data)
        return len(text)

    def flush(self) -> None:
        self.raw.flush()
