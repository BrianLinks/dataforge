"""Project configuration: strict parsing with path-aware error messages."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dataforge.errors import ConfigError
from dataforge.ingest import FORMATS, safe_path
from dataforge.notify import parse_notifications
from dataforge.schema import Schema

_PROJECT_KEYS = {"database", "output_dir", "datasets", "notifications"}
_DATASET_KEYS = {
    "name", "path", "format", "delimiter", "schema", "freshness", "distribution",
    "completeness", "validity", "rules", "rules_max_failure_rate", "chunk_size", "references",
}


@dataclass(frozen=True)
class DatasetConfig:
    name: str
    path: Path
    schema: Schema
    format: str | None = None
    delimiter: str | None = None
    freshness: dict[str, Any] | None = None
    distribution: dict[str, Any] = field(default_factory=dict)
    completeness: dict[str, Any] = field(default_factory=dict)
    validity: dict[str, Any] = field(default_factory=dict)
    rules: dict[str, str] = field(default_factory=dict)
    rules_max_failure_rate: float = 0.0
    chunk_size: int = 5000
    references: tuple[dict[str, Any], ...] = ()

    def fingerprint(self) -> dict[str, Any]:
        """Everything that can change a run's outcome, for the run-id hash."""
        return {
            "schema": self.schema.to_dict(), "format": self.format, "delimiter": self.delimiter,
            "freshness": self.freshness, "distribution": self.distribution,
            "completeness": self.completeness, "validity": self.validity,
            "rules": self.rules, "rules_max_failure_rate": self.rules_max_failure_rate,
            "references": [{**r, "path": str(r["path"])} for r in self.references],
        }


@dataclass(frozen=True)
class ProjectConfig:
    base_dir: Path
    database: Path
    output_dir: Path
    datasets: tuple[DatasetConfig, ...]
    notifications: tuple[Any, ...] = ()

    def dataset(self, name: str) -> DatasetConfig:
        for d in self.datasets:
            if d.name == name:
                return d
        raise ConfigError(f"no dataset named {name!r}; known: {[d.name for d in self.datasets]}")


def load_project(path: str | Path) -> ProjectConfig:
    cfg_path = Path(path)
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {cfg_path}") from None
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{cfg_path}: invalid JSON ({exc})") from exc
    return parse_project(raw, cfg_path.resolve().parent)


def parse_project(raw: Any, base: Path) -> ProjectConfig:
    if not isinstance(raw, dict):
        raise ConfigError("config: expected an object")
    unknown = set(raw) - _PROJECT_KEYS
    if unknown:
        raise ConfigError(f"config: unknown keys {sorted(unknown)}")
    datasets_raw = raw.get("datasets")
    if not isinstance(datasets_raw, list) or not datasets_raw:
        raise ConfigError("config.datasets: must be a non-empty list")
    datasets = tuple(_parse_dataset(i, d, base) for i, d in enumerate(datasets_raw))
    names = [d.name for d in datasets]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ConfigError(f"config.datasets: duplicate names {dupes}")
    for key, default in (("database", ".dataforge/dataforge.db"), ("output_dir", "out")):
        if not isinstance(raw.get(key, default), str) or not raw.get(key, default):
            raise ConfigError(f"config.{key}: expected a path string")
    return ProjectConfig(
        base_dir=base,
        database=safe_path(base, raw.get("database", ".dataforge/dataforge.db")),
        output_dir=safe_path(base, raw.get("output_dir", "out")),
        datasets=datasets,
        notifications=parse_notifications(raw.get("notifications", []), base),
    )


def _num(where: str, value: Any, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
        raise ConfigError(f"{where}: must be a number in [{lo}, {hi}]")
    return float(value)


def _parse_dataset(i: int, raw: Any, base: Path) -> DatasetConfig:
    where = f"config.datasets[{i}]"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: expected an object")
    unknown = set(raw) - _DATASET_KEYS
    if unknown:
        raise ConfigError(f"{where}: unknown keys {sorted(unknown)}")
    for req in ("name", "path", "schema"):
        if not isinstance(raw.get(req), str) or not raw[req]:
            raise ConfigError(f"{where}.{req}: required string")
    fmt, delim = raw.get("format"), raw.get("delimiter")
    if fmt is not None and fmt not in FORMATS:
        raise ConfigError(f"{where}.format: choose from {list(FORMATS)}")
    if delim is not None and (not isinstance(delim, str) or len(delim) != 1):
        raise ConfigError(f"{where}.delimiter: expected a single character")
    schema_path = safe_path(base, raw["schema"])
    try:
        schema = Schema.from_json(schema_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"{where}.schema: file not found: {raw['schema']}") from None
    freshness = raw.get("freshness")
    if freshness is not None:
        allowed = {"column", "max_age_hours", "group_by", "max_stale_rate"}
        if (not isinstance(freshness, dict) or not {"column", "max_age_hours"} <= set(freshness)
                or set(freshness) - allowed):
            raise ConfigError(f"{where}.freshness: expected {{column, max_age_hours}} plus optional "
                              "group_by, max_stale_rate")
        if freshness["column"] not in schema.field_names:
            raise ConfigError(f"{where}.freshness.column: unknown field {freshness['column']!r}")
        _num(f"{where}.freshness.max_age_hours", freshness["max_age_hours"], 0, 1e6)
        if "group_by" in freshness and freshness["group_by"] not in schema.field_names:
            raise ConfigError(f"{where}.freshness.group_by: unknown field {freshness['group_by']!r}")
        if "max_stale_rate" in freshness:
            _num(f"{where}.freshness.max_stale_rate", freshness["max_stale_rate"], 0, 1)
    dist = raw.get("distribution", {})
    if not isinstance(dist, dict) or set(dist) - {"columns", "psi_alert"}:
        raise ConfigError(f"{where}.distribution: allowed keys are columns, psi_alert")
    if "psi_alert" in dist:
        _num(f"{where}.distribution.psi_alert", dist["psi_alert"], 0, 10)
    comp = raw.get("completeness", {})
    if not isinstance(comp, dict) or set(comp) - {"max_null_rate"}:
        raise ConfigError(f"{where}.completeness: allowed keys are max_null_rate")
    if "max_null_rate" in comp:
        _num(f"{where}.completeness.max_null_rate", comp["max_null_rate"], 0, 1)
    val = raw.get("validity", {})
    if not isinstance(val, dict) or set(val) - {"max_failure_rate"}:
        raise ConfigError(f"{where}.validity: allowed keys are max_failure_rate")
    if "max_failure_rate" in val:
        _num(f"{where}.validity.max_failure_rate", val["max_failure_rate"], 0, 1)
    rules = raw.get("rules", {})
    if not isinstance(rules, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in rules.items()):
        raise ConfigError(f"{where}.rules: expected a {{name: expression}} object")
    chunk = raw.get("chunk_size", 5000)
    if isinstance(chunk, bool) or not isinstance(chunk, int) or chunk < 1:
        raise ConfigError(f"{where}.chunk_size: must be a positive integer")
    references = _parse_references(where, raw.get("references", []), schema, base)
    return DatasetConfig(
        name=raw["name"], path=safe_path(base, raw["path"]), schema=schema,
        format=raw.get("format"), delimiter=raw.get("delimiter"), freshness=freshness,
        distribution=dist, completeness=comp, validity=val, rules=dict(rules),
        rules_max_failure_rate=_num(f"{where}.rules_max_failure_rate",
                                    raw.get("rules_max_failure_rate", 0.0), 0, 1),
        chunk_size=chunk, references=references,
    )


def _parse_references(where: str, raw: Any, schema: Schema, base: Path) -> tuple[dict[str, Any], ...]:
    if not isinstance(raw, list):
        raise ConfigError(f"{where}.references: expected a list")
    out = []
    for j, ref in enumerate(raw):
        at = f"{where}.references[{j}]"
        if not isinstance(ref, dict) or set(ref) - {"column", "path", "key", "format", "max_failure_rate"}:
            raise ConfigError(f"{at}: allowed keys are column, path, key, format, max_failure_rate")
        for req in ("column", "path", "key"):
            if not isinstance(ref.get(req), str) or not ref[req]:
                raise ConfigError(f"{at}.{req}: required string")
        if ref["column"] not in schema.field_names:
            raise ConfigError(f"{at}.column: unknown field {ref['column']!r}")
        if ref.get("format") is not None and ref["format"] not in FORMATS:
            raise ConfigError(f"{at}.format: choose from {list(FORMATS)}")
        out.append({
            "column": ref["column"], "path": safe_path(base, ref["path"]), "key": ref["key"],
            "format": ref.get("format"),
            "max_failure_rate": _num(f"{at}.max_failure_rate", ref.get("max_failure_rate", 0.0), 0, 1),
        })
    return tuple(out)
