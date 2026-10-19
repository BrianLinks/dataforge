"""Key-based comparison of two datasets (e.g. yesterday's export vs today's).

Two streaming passes keep memory proportional to the number of keys, not the row width:
pass 1 stores ``key -> digest`` for the old file; pass 2 classifies each new row as added,
unchanged or changed. Changed keys are then looked up again in the old file to report which
columns differ, for a bounded sample.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from dataforge.errors import DataForgeError
from dataforge.ingest import open_source
from dataforge.schema import is_null

SAMPLE_LIMIT = 25
EXPLAIN_LIMIT = 10_000  # changed rows whose column-level differences are computed


class CompareError(DataForgeError):
    pass


@dataclass
class CellChange:
    key: tuple[str, ...]
    column: str
    old: str
    new: str


@dataclass
class DiffResult:
    old_rows: int = 0
    new_rows: int = 0
    added: int = 0
    removed: int = 0
    changed: int = 0
    unchanged: int = 0
    duplicate_keys_old: int = 0
    duplicate_keys_new: int = 0
    columns_added: list[str] = field(default_factory=list)
    columns_removed: list[str] = field(default_factory=list)
    changes_by_column: dict[str, int] = field(default_factory=dict)
    added_sample: list[tuple[str, ...]] = field(default_factory=list)
    removed_sample: list[tuple[str, ...]] = field(default_factory=list)
    change_sample: list[CellChange] = field(default_factory=list)
    explained_rows: int = 0          # changed rows included in changes_by_column

    @property
    def identical(self) -> bool:
        return not (self.added or self.removed or self.changed or self.columns_added or self.columns_removed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "old_rows": self.old_rows, "new_rows": self.new_rows, "added": self.added,
            "removed": self.removed, "changed": self.changed, "unchanged": self.unchanged,
            "duplicate_keys_old": self.duplicate_keys_old, "duplicate_keys_new": self.duplicate_keys_new,
            "columns_added": self.columns_added, "columns_removed": self.columns_removed,
            "changes_by_column": dict(sorted(self.changes_by_column.items())),
            "explained_rows": self.explained_rows,
            "added_sample": [list(k) for k in self.added_sample],
            "removed_sample": [list(k) for k in self.removed_sample],
            "change_sample": [{"key": list(c.key), "column": c.column, "old": c.old, "new": c.new}
                              for c in self.change_sample],
        }


def _norm(value: Any) -> str:
    if is_null(value):
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True)
    return str(value).strip()


def _key(row: dict[str, Any], keys: list[str]) -> tuple[str, ...]:
    return tuple(_norm(row.get(k)) for k in keys)


def _digest(row: dict[str, Any], columns: list[str]) -> bytes:
    payload = "\x1f".join(_norm(row.get(c)) for c in columns)
    return hashlib.blake2b(payload.encode(), digest_size=12).digest()


def compare_sources(old_path: str, new_path: str, keys: list[str],
                    ignore: list[str] | None = None, sample: int = SAMPLE_LIMIT,
                    explain_limit: int = EXPLAIN_LIMIT) -> DiffResult:
    if not keys:
        raise CompareError("at least one key column is required")
    old_src, new_src = open_source(old_path), open_source(new_path)
    ignore_set = set(ignore or [])
    result = DiffResult()

    # Pass 1: digest every old row. Column sets are read from the first rows of each file.
    old_digests: dict[tuple[str, ...], bytes] = {}
    old_cols: list[str] = []
    for row in old_src.rows():
        if not old_cols:
            old_cols = list(row.data)
            _require_keys(keys, old_cols, "old")
        result.old_rows += 1
        k = _key(row.data, keys)
        if k in old_digests:
            result.duplicate_keys_old += 1
            continue
        old_digests[k] = b""  # placeholder; real digest needs the shared column set (below)
    new_cols = _peek_columns(new_path)
    _require_keys(keys, new_cols, "new")
    result.columns_added = [c for c in new_cols if c not in old_cols and c not in ignore_set]
    result.columns_removed = [c for c in old_cols if c not in new_cols and c not in ignore_set]
    shared = [c for c in old_cols if c in new_cols and c not in ignore_set and c not in keys]

    old_digests.clear()
    for row in open_source(old_path).rows():
        k = _key(row.data, keys)
        old_digests.setdefault(k, _digest(row.data, shared))

    # Pass 2: classify new rows.
    seen: set[tuple[str, ...]] = set()
    changed_keys: set[tuple[str, ...]] = set()
    for row in new_src.rows():
        result.new_rows += 1
        k = _key(row.data, keys)
        if k in seen:
            result.duplicate_keys_new += 1
            continue
        seen.add(k)
        old_digest = old_digests.get(k)
        if old_digest is None:
            result.added += 1
            if len(result.added_sample) < sample:
                result.added_sample.append(k)
        elif old_digest == _digest(row.data, shared):
            result.unchanged += 1
        else:
            result.changed += 1
            if len(changed_keys) < explain_limit:
                changed_keys.add(k)
    for k in old_digests:
        if k not in seen:
            result.removed += 1
            if len(result.removed_sample) < sample:
                result.removed_sample.append(k)

    # Pass 3 (bounded): explain which columns differ for a sample of changed keys.
    if changed_keys and shared:
        old_rows: dict[tuple[str, ...], dict[str, Any]] = {}
        for row in open_source(old_path).rows():
            k = _key(row.data, keys)
            if k in changed_keys and k not in old_rows:
                old_rows[k] = row.data
        counted: set[tuple[str, ...]] = set()
        for row in open_source(new_path).rows():
            k = _key(row.data, keys)
            if k not in old_rows or k in counted:
                continue
            counted.add(k)
            result.explained_rows += 1
            for col in shared:
                a, b = _norm(old_rows[k].get(col)), _norm(row.data.get(col))
                if a != b:
                    result.changes_by_column[col] = result.changes_by_column.get(col, 0) + 1
                    if len(result.change_sample) < sample:
                        result.change_sample.append(CellChange(k, col, a, b))
    return result


def _require_keys(keys: list[str], columns: list[str], label: str) -> None:
    missing = [k for k in keys if k not in columns]
    if missing:
        raise CompareError(f"key column(s) {missing} not found in the {label} file; columns: {columns}")


def _peek_columns(path: str) -> list[str]:
    src = open_source(path)
    for row in src.rows():
        return list(row.data)
    return list(src.columns)


def summarize(result: DiffResult) -> list[str]:
    lines = [f"old: {result.old_rows} rows, new: {result.new_rows} rows"]
    lines.append(f"added {result.added}, removed {result.removed}, changed {result.changed}, "
                 f"unchanged {result.unchanged}")
    if result.duplicate_keys_old or result.duplicate_keys_new:
        lines.append(f"duplicate keys: old {result.duplicate_keys_old}, new {result.duplicate_keys_new} "
                     "(first occurrence used)")
    if result.columns_added:
        lines.append(f"columns added: {result.columns_added}")
    if result.columns_removed:
        lines.append(f"columns removed: {result.columns_removed}")
    top = Counter(result.changes_by_column).most_common(5)
    if top:
        scope = "" if result.explained_rows >= result.changed else (
            f" (counted over the first {result.explained_rows} of {result.changed} changed rows)")
        lines.append("most-changed columns: " + ", ".join(f"{c} ({n})" for c, n in top) + scope)
    for c in result.change_sample[:5]:
        lines.append(f"  key={'/'.join(c.key)} {c.column}: {c.old!r} -> {c.new!r}")
    return lines
