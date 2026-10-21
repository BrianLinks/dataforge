"""Declarative transformation steps. Each step maps a row (dict) to a row, or ``None`` to drop it."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from dataforge.checks.dsl import NullOperand, Rule, RuleEvalError, compile_rule
from dataforge.errors import PipelineError, RuleSyntaxError
from dataforge.schema import FIELD_TYPES, CoerceError, coerce, is_null
from dataforge.schema.coerce import NULL_TOKENS

ON_ERROR = ("null", "drop", "fail")


@dataclass
class StepStats:
    name: str
    rows_in: int = 0
    rows_out: int = 0
    errors: int = 0


class Step:
    kind = ""

    def __init__(self, spec: dict[str, Any]) -> None:
        self.spec = spec
        self.stats = StepStats(self._label())

    def _label(self) -> str:
        return self.kind

    def output_columns(self, columns: list[str]) -> list[str]:
        return columns

    def run(self, row: dict[str, Any]) -> dict[str, Any] | None:
        self.stats.rows_in += 1
        out = self.apply(row)
        if out is not None:
            self.stats.rows_out += 1
        return out

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:  # pragma: no cover
        raise NotImplementedError

    def _columns(self, row: dict[str, Any]) -> list[str]:
        cols = self.spec.get("columns")
        return list(row) if cols is None else list(cols)


def _check_keys(spec: dict[str, Any], required: set[str], optional: set[str]) -> None:
    kind = spec.get("op")
    missing = required - set(spec)
    unknown = set(spec) - required - optional - {"op"}
    if missing:
        raise PipelineError(f"step {kind!r}: missing {sorted(missing)}")
    if unknown:
        raise PipelineError(f"step {kind!r}: unknown keys {sorted(unknown)}")


class Trim(Step):
    kind = "trim"

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        for c in self._columns(row):
            if isinstance(row.get(c), str):
                row[c] = row[c].strip()
        return row


class Lower(Trim):
    kind = "lower"

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        for c in self._columns(row):
            if isinstance(row.get(c), str):
                row[c] = row[c].lower()
        return row


class Upper(Trim):
    kind = "upper"

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        for c in self._columns(row):
            if isinstance(row.get(c), str):
                row[c] = row[c].upper()
        return row


class Rename(Step):
    kind = "rename"

    def output_columns(self, columns: list[str]) -> list[str]:
        mapping = self.spec["mapping"]
        return [mapping.get(c, c) for c in columns]

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        mapping = self.spec["mapping"]
        return {mapping.get(k, k): v for k, v in row.items()}


class Select(Step):
    kind = "select"

    def output_columns(self, columns: list[str]) -> list[str]:
        return list(self.spec["columns"])

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        return {c: row.get(c) for c in self.spec["columns"]}


class Cast(Step):
    kind = "cast"

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        col = self.spec["column"]
        value = row.get(col)
        if is_null(value):
            row[col] = None
            return row
        try:
            row[col] = coerce(self.spec["type"], value)
        except CoerceError as exc:
            self.stats.errors += 1
            mode = self.spec.get("on_error", "null")
            if mode == "fail":
                raise PipelineError(f"cast {col!r} to {self.spec['type']}: {exc}") from exc
            if mode == "drop":
                return None
            row[col] = None
        return row


class FillNull(Step):
    kind = "fill_null"

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        col = self.spec["column"]
        if is_null(row.get(col)):
            row[col] = self.spec["value"]
        return row


class DropNull(Step):
    kind = "drop_null"

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        return None if any(is_null(row.get(c)) for c in self.spec["columns"]) else row


class Dedupe(Step):
    kind = "dedupe"

    def __init__(self, spec: dict[str, Any]) -> None:
        super().__init__(spec)
        self.seen: set[tuple[Any, ...]] = set()

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        key = tuple(row.get(k) for k in self.spec["keys"])
        if key in self.seen:
            return None
        self.seen.add(key)
        return row


class _Expr(Step):
    rule: Rule

    def __init__(self, spec: dict[str, Any]) -> None:
        super().__init__(spec)
        try:
            self.rule = compile_rule(spec["expr"])
        except RuleSyntaxError as exc:
            raise PipelineError(f"step {self.kind!r}: bad expression: {exc}") from exc

    def _typed(self, row: dict[str, Any]) -> dict[str, Any]:
        """Best-effort numeric typing so ``amount > 10`` works on CSV strings.

        Only the fields the expression references are converted; typing every column of
        every row dominated the runtime before this was restricted.
        """
        return {k: _loose(row[k]) for k in self.rule.fields if k in row}


def _loose(v: Any) -> Any:
    if v is None:
        return None
    if not isinstance(v, str):
        return None if is_null(v) else v
    text = v.strip()
    if not text or text.lower() in NULL_TOKENS:
        return None
    if "_" in text:
        return v  # Python would read 1_000 as a number; DataForge does not
    try:
        return int(text)
    except ValueError:
        pass
    try:
        number = float(text)
    except ValueError:
        return v
    return number if math.isfinite(number) else v


class Filter(_Expr):
    kind = "filter"

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        try:
            verdict = self.rule.evaluate(self._typed(row))
        except RuleEvalError:
            self.stats.errors += 1
            return None
        if verdict is None:
            return row if self.spec.get("keep_null", False) else None
        return row if verdict else None


class Derive(_Expr):
    kind = "derive"

    def output_columns(self, columns: list[str]) -> list[str]:
        col = self.spec["column"]
        return columns if col in columns else [*columns, col]

    def apply(self, row: dict[str, Any]) -> dict[str, Any] | None:
        from dataforge.checks.dsl import _eval  # evaluation of a value, not a predicate

        try:
            row[self.spec["column"]] = _eval(self.rule.ast, self._typed(row))
        except NullOperand:
            row[self.spec["column"]] = None
        except RuleEvalError:
            self.stats.errors += 1
            row[self.spec["column"]] = None
        return row


@dataclass(frozen=True)
class _Def:
    cls: type[Step]
    required: set[str]
    optional: set[str] = field(default_factory=set)


REGISTRY: dict[str, _Def] = {
    "trim": _Def(Trim, set(), {"columns"}),
    "lower": _Def(Lower, set(), {"columns"}),
    "upper": _Def(Upper, set(), {"columns"}),
    "rename": _Def(Rename, {"mapping"}),
    "select": _Def(Select, {"columns"}),
    "cast": _Def(Cast, {"column", "type"}, {"on_error"}),
    "fill_null": _Def(FillNull, {"column", "value"}),
    "drop_null": _Def(DropNull, {"columns"}),
    "dedupe": _Def(Dedupe, {"keys"}),
    "filter": _Def(Filter, {"expr"}, {"keep_null"}),
    "derive": _Def(Derive, {"column", "expr"}),
}


def build_step(spec: Any) -> Step:
    if not isinstance(spec, dict) or not isinstance(spec.get("op"), str):
        raise PipelineError("each step must be an object with an 'op' string")
    definition = REGISTRY.get(spec["op"])
    if definition is None:
        raise PipelineError(f"unknown step {spec['op']!r}; known: {sorted(REGISTRY)}")
    _check_keys(spec, definition.required, definition.optional)
    for key in ("column", "expr", "type", "on_error"):
        if key in spec and not isinstance(spec[key], str):
            raise PipelineError(f"step {spec['op']!r}.{key}: expected a string")
    for key in ("columns", "keys"):
        if key in spec and (not isinstance(spec[key], list) or not all(isinstance(c, str) for c in spec[key])):
            raise PipelineError(f"step {spec['op']!r}.{key}: expected a list of strings")
    if spec["op"] == "rename" and not (isinstance(spec["mapping"], dict) and
                                       all(isinstance(v, str) for v in spec["mapping"].values())):
        raise PipelineError("rename.mapping: expected {old: new} strings")
    if spec["op"] == "cast":
        if spec["type"] not in FIELD_TYPES:
            raise PipelineError(f"cast.type: {spec['type']!r} not in {list(FIELD_TYPES)}")
        if spec.get("on_error", "null") not in ON_ERROR:
            raise PipelineError(f"cast.on_error: choose from {list(ON_ERROR)}")
    return definition.cls(dict(spec))
