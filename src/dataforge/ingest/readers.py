"""Chunk-friendly readers for CSV, JSON (array of objects) and JSONL sources.

Every reader yields ``Row`` objects lazily, so memory stays flat regardless of file size.
Rows that cannot be parsed are not dropped silently: they are surfaced as ``Quarantined``
records with a reason so the quality report can account for every input line.
"""
from __future__ import annotations

import codecs
import csv
import io
import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from dataforge.errors import IngestError

T = TypeVar("T")
FORMATS = ("csv", "json", "jsonl")
_DELIMS = ",;\t|"
_EXT = {".csv": "csv", ".tsv": "csv", ".json": "json", ".jsonl": "jsonl", ".ndjson": "jsonl"}


@dataclass(frozen=True)
class Row:
    index: int  # 1-based position of the record in the source (excluding the CSV header)
    data: dict[str, Any]


@dataclass(frozen=True)
class Quarantined:
    index: int
    reason: str
    raw: str


Record = Row | Quarantined


@dataclass
class Source:
    """A lazily read dataset plus bookkeeping filled in as it is consumed."""

    path: Path
    format: str
    encoding: str
    columns: list[str] = field(default_factory=list)
    rows_read: int = 0
    rows_quarantined: int = 0
    quarantine_sample: list[Quarantined] = field(default_factory=list)
    _factory: Any = None

    def records(self) -> Iterator[Record]:
        for rec in self._factory():
            if isinstance(rec, Quarantined):
                self.rows_quarantined += 1
                if len(self.quarantine_sample) < 100:
                    self.quarantine_sample.append(rec)
            else:
                self.rows_read += 1
            yield rec

    def rows(self) -> Iterator[Row]:
        for rec in self.records():
            if isinstance(rec, Row):
                yield rec


def detect_format(path: Path, explicit: str | None = None) -> str:
    if explicit:
        if explicit not in FORMATS:
            raise IngestError(f"unsupported format {explicit!r}; choose from {list(FORMATS)}")
        return explicit
    fmt = _EXT.get(path.suffix.lower())
    if fmt is None:
        raise IngestError(f"cannot infer format from extension {path.suffix!r}")
    return fmt


def detect_encoding(path: Path) -> str:
    with open(path, "rb") as handle:
        head = handle.read(4)
        if head.startswith(codecs.BOM_UTF8):
            return "utf-8-sig"
        if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return "utf-16"
        handle.seek(0)
        sample = handle.read(1 << 16)
    try:
        sample.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError as exc:
        # A multibyte character cut at the sample boundary is not evidence of a bad file.
        if exc.start >= len(sample) - 3 and len(sample) == 1 << 16:
            return "utf-8"
        return "latin-1"


def detect_delimiter(sample: str, default: str = ",") -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=_DELIMS).delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in _DELIMS}
        best = max(counts, key=lambda d: counts[d])
        return best if counts[best] else default


def open_source(path: str | Path, fmt: str | None = None, delimiter: str | None = None) -> Source:
    p = Path(path)
    if not p.is_file():
        raise IngestError(f"source file not found: {p}")
    if p.stat().st_size == 0:
        raise IngestError(f"source file is empty: {p}")
    chosen = detect_format(p, fmt)
    enc = detect_encoding(p)
    src = Source(path=p, format=chosen, encoding=enc)
    if chosen == "csv":
        src._factory = lambda: _read_csv(src, delimiter or ("\t" if p.suffix == ".tsv" else None))
    elif chosen == "jsonl":
        src._factory = lambda: _read_jsonl(src)
    else:
        src._factory = lambda: _read_json_array(src)
    return src


def _read_csv(src: Source, delimiter: str | None) -> Iterator[Record]:
    with open(src.path, encoding=src.encoding, newline="", errors="replace") as handle:
        sample = handle.read(1 << 14)
        handle.seek(0)
        delim = delimiter or detect_delimiter(sample)
        reader = csv.reader(handle, delimiter=delim)
        try:
            header = [h.strip() for h in next(reader)]
        except StopIteration:
            raise IngestError(f"{src.path}: no header row") from None
        if not any(header):
            raise IngestError(f"{src.path}: header row is blank")
        dupes = sorted({h for h in header if header.count(h) > 1})
        if dupes:
            raise IngestError(f"{src.path}: duplicate column names {dupes}")
        src.columns = header
        width = len(header)
        index = 0
        while True:
            try:
                fields = next(reader)
            except StopIteration:
                break
            except csv.Error as exc:  # e.g. a field larger than csv.field_size_limit, stray NUL
                raise IngestError(f"{src.path}: cannot parse CSV near record {index + 1}: {exc}") from exc
            if not fields:
                continue  # fully blank line
            index += 1
            if len(fields) != width:
                yield Quarantined(index, f"expected {width} columns, found {len(fields)}", delim.join(fields))
                continue
            yield Row(index, dict(zip(header, fields, strict=True)))


def _read_jsonl(src: Source) -> Iterator[Record]:
    columns: dict[str, None] = {}
    index = 0
    with open(src.path, encoding=src.encoding, errors="replace") as handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            index += 1
            try:
                obj = json.loads(text)
            except json.JSONDecodeError as exc:
                yield Quarantined(index, f"invalid JSON: {exc.msg}", text[:200])
                continue
            except RecursionError:
                yield Quarantined(index, "JSON is nested too deeply", text[:200])
                continue
            if not isinstance(obj, dict):
                yield Quarantined(index, "record is not an object", text[:200])
                continue
            for key in obj:
                columns.setdefault(key)
            src.columns = list(columns)
            yield Row(index, obj)


def _read_json_array(src: Source, block: int = 1 << 16) -> Iterator[Record]:
    """Incrementally parse a top-level JSON array without loading the whole file."""
    decoder = json.JSONDecoder()
    columns: dict[str, None] = {}
    index = 0
    with open(src.path, encoding=src.encoding, errors="replace") as handle:
        buf = ""
        pos = 0
        eof = False

        def fill() -> None:
            nonlocal buf, pos, eof
            chunk = handle.read(block)
            if not chunk:
                eof = True
                return
            buf = buf[pos:] + chunk
            pos = 0

        def skip_ws() -> None:
            nonlocal pos
            while True:
                while pos < len(buf) and buf[pos] in " \t\r\n":
                    pos += 1
                if pos < len(buf) or eof:
                    return
                fill()

        fill()
        skip_ws()
        if pos >= len(buf) or buf[pos] != "[":
            raise IngestError(f"{src.path}: expected a JSON array of objects")
        pos += 1
        first = True
        while True:
            skip_ws()
            if pos >= len(buf):
                raise IngestError(f"{src.path}: unexpected end of file inside array")
            if buf[pos] == "]":
                return
            if not first:
                if buf[pos] != ",":
                    raise IngestError(f"{src.path}: expected ',' between records")
                pos += 1
                skip_ws()
            first = False
            while True:
                try:
                    obj, end = decoder.raw_decode(buf, pos)
                    if end == len(buf) and not eof:
                        raise json.JSONDecodeError("possibly truncated number", buf, end)
                    break
                except json.JSONDecodeError as exc:
                    if eof:
                        raise IngestError(f"{src.path}: invalid JSON near record {index + 1}: {exc.msg}") from exc
                    fill()
                except RecursionError as exc:
                    raise IngestError(f"{src.path}: JSON near record {index + 1} is nested too deeply") from exc
            pos = end
            index += 1
            if not isinstance(obj, dict):
                yield Quarantined(index, "record is not an object", json.dumps(obj)[:200])
                continue
            for key in obj:
                columns.setdefault(key)
            src.columns = list(columns)
            yield Row(index, obj)


def chunked(items: Iterable[T], size: int) -> Iterator[list[T]]:
    if size < 1:
        raise ValueError("chunk size must be >= 1")
    batch: list[T] = []
    for item in items:
        batch.append(item)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def write_csv(path: str | Path, columns: list[str], rows: Iterable[dict[str, Any]]) -> int:
    count = 0
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: _cell(row.get(k)) for k in columns})
            count += 1
    return count


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def dumps_row(row: dict[str, Any]) -> str:
    buf = io.StringIO()
    json.dump(row, buf, sort_keys=True, default=_cell)
    return buf.getvalue()
