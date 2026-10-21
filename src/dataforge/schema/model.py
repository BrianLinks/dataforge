"""Versioned schema definitions with strict, path-aware validation of the definition itself."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from dataforge.errors import SchemaError

FIELD_TYPES = ("string", "integer", "float", "boolean", "date", "datetime")
_FIELD_KEYS = {
    "name", "type", "nullable", "unique", "min", "max", "pattern",
    "enum", "min_length", "max_length", "description",
}
_SCHEMA_KEYS = {"name", "version", "fields", "rules", "primary_key", "description"}
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class Field:
    name: str
    type: str = "string"
    nullable: bool = True
    unique: bool = False
    min: float | str | None = None
    max: float | str | None = None
    pattern: str | None = None
    enum: tuple[Any, ...] | None = None
    min_length: int | None = None
    max_length: int | None = None
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "type": self.type}
        if not self.nullable:
            out["nullable"] = False
        if self.unique:
            out["unique"] = True
        for key in ("min", "max", "pattern", "min_length", "max_length"):
            value = getattr(self, key)
            if value is not None:
                out[key] = value
        if self.enum is not None:
            out["enum"] = list(self.enum)
        if self.description:
            out["description"] = self.description
        return out


@dataclass(frozen=True)
class Schema:
    name: str
    version: int
    fields: tuple[Field, ...]
    rules: tuple[str, ...] = ()
    primary_key: tuple[str, ...] = ()
    description: str = ""
    _index: dict[str, Field] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_index", {f.name: f for f in self.fields})

    def field(self, name: str) -> Field:
        try:
            return self._index[name]
        except KeyError:
            raise SchemaError(f"unknown field {name!r} in schema {self.name!r}") from None

    @property
    def field_names(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.fields)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "version": self.version,
            "fields": [f.to_dict() for f in self.fields],
        }
        if self.rules:
            out["rules"] = list(self.rules)
        if self.primary_key:
            out["primary_key"] = list(self.primary_key)
        if self.description:
            out["description"] = self.description
        return out

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> Schema:
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SchemaError(f"schema is not valid JSON: {exc}") from exc
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: Any) -> Schema:
        if not isinstance(raw, dict):
            raise SchemaError("schema: expected an object")
        unknown = set(raw) - _SCHEMA_KEYS
        if unknown:
            raise SchemaError(f"schema: unknown keys {sorted(unknown)}")
        name = raw.get("name")
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise SchemaError("schema.name: must be an identifier")
        version = raw.get("version", 1)
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise SchemaError("schema.version: must be an integer >= 1")
        raw_fields = raw.get("fields")
        if not isinstance(raw_fields, list) or not raw_fields:
            raise SchemaError("schema.fields: must be a non-empty list")
        fields = tuple(_parse_field(i, f) for i, f in enumerate(raw_fields))
        names = [f.name for f in fields]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise SchemaError(f"schema.fields: duplicate names {dupes}")
        rules = raw.get("rules", [])
        if not isinstance(rules, list) or not all(isinstance(r, str) for r in rules):
            raise SchemaError("schema.rules: must be a list of strings")
        pk = raw.get("primary_key", [])
        if not isinstance(pk, list) or not all(isinstance(p, str) for p in pk):
            raise SchemaError("schema.primary_key: must be a list of field names")
        missing = [p for p in pk if p not in names]
        if missing:
            raise SchemaError(f"schema.primary_key: unknown fields {missing}")
        return cls(
            name=name,
            version=version,
            fields=fields,
            rules=tuple(rules),
            primary_key=tuple(pk),
            description=str(raw.get("description", "")),
        )


def _parse_field(index: int, raw: Any) -> Field:
    where = f"schema.fields[{index}]"
    if not isinstance(raw, dict):
        raise SchemaError(f"{where}: expected an object")
    unknown = set(raw) - _FIELD_KEYS
    if unknown:
        raise SchemaError(f"{where}: unknown keys {sorted(unknown)}")
    name = raw.get("name")
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise SchemaError(f"{where}.name: must be an identifier")
    ftype = raw.get("type", "string")
    if ftype not in FIELD_TYPES:
        raise SchemaError(f"{where}.type: {ftype!r} not in {list(FIELD_TYPES)}")
    pattern = raw.get("pattern")
    if pattern is not None:
        if not isinstance(pattern, str):
            raise SchemaError(f"{where}.pattern: must be a string")
        if ftype != "string":
            raise SchemaError(f"{where}.pattern: only valid on string fields")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise SchemaError(f"{where}.pattern: invalid regex ({exc})") from exc
    for key in ("min_length", "max_length"):
        val = raw.get(key)
        if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 0):
            raise SchemaError(f"{where}.{key}: must be a non-negative integer")
    lo, hi = raw.get("min"), raw.get("max")
    for key, val in (("min", lo), ("max", hi)):
        if val is not None and ftype in ("integer", "float"):
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise SchemaError(f"{where}.{key}: must be numeric for {ftype} fields")
    if lo is not None and hi is not None and ftype in ("integer", "float") and lo > hi:
        raise SchemaError(f"{where}: min is greater than max")
    enum = raw.get("enum")
    if enum is not None and (not isinstance(enum, list) or not enum):
        raise SchemaError(f"{where}.enum: must be a non-empty list")
    if enum is not None and not all(isinstance(v, (str, int, float, bool)) for v in enum):
        raise SchemaError(f"{where}.enum: values must be strings, numbers or booleans")
    return Field(
        name=name,
        type=ftype,
        nullable=bool(raw.get("nullable", True)),
        unique=bool(raw.get("unique", False)),
        min=lo,
        max=hi,
        pattern=pattern,
        enum=tuple(enum) if enum is not None else None,
        min_length=raw.get("min_length"),
        max_length=raw.get("max_length"),
        description=str(raw.get("description", "")),
    )
