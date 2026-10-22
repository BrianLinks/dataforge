"""A small, safe expression language for cross-field rules.

Example: ``end_date >= start_date and amount > 0 and lower(status) != 'void'``

The language is parsed by a hand-written Pratt-style parser into an AST that is walked by an
interpreter. There is no ``eval``/``exec`` anywhere, so rules cannot reach Python internals.

Null semantics: any arithmetic or comparison involving a null (``None``) operand raises
``NullOperand``; the engine treats such rows as "rule not applicable" rather than a failure.
Use ``is_null(x)`` / ``coalesce(x, y)`` to reason about nulls explicitly.
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from dataforge.errors import DataForgeError, RuleSyntaxError

MAX_SOURCE_LEN = 1000
MAX_DEPTH = 40


class NullOperand(DataForgeError):
    """A null value reached an operator that cannot handle it."""


class RuleEvalError(DataForgeError):
    """A rule could not be evaluated for a row (type error, division by zero, ...)."""


# --- tokens -----------------------------------------------------------------------------
_TOKEN_RE = re.compile(
    r"""\s*(?:
        (?P<num>\d+\.\d+|\d+)
      | (?P<str>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
      | (?P<op><=|>=|==|!=|[-+*/%<>(),])
      | (?P<id>[A-Za-z_][A-Za-z0-9_]*)
    )""",
    re.VERBOSE,
)
_KEYWORDS = {"and", "or", "not", "true", "false", "null"}


@dataclass(frozen=True)
class Token:
    kind: str  # num | str | op | id | kw | end
    text: str
    pos: int


def tokenize(src: str) -> list[Token]:
    if not isinstance(src, str):
        raise RuleSyntaxError(f"a rule must be a string, got {type(src).__name__}")
    if len(src) > MAX_SOURCE_LEN:
        raise RuleSyntaxError(f"rule is longer than {MAX_SOURCE_LEN} characters")
    tokens: list[Token] = []
    pos = 0
    while pos < len(src):
        if src[pos:].strip() == "":
            break
        m = _TOKEN_RE.match(src, pos)
        if m is None or m.end() == pos:
            raise RuleSyntaxError(f"unexpected character {src[pos:].lstrip()[:1]!r} at {pos}")
        kind = m.lastgroup or ""
        text = m.group(kind)
        start = m.start(kind)
        if kind == "id" and text.lower() in _KEYWORDS:
            kind, text = "kw", text.lower()
        tokens.append(Token(kind, text, start))
        pos = m.end()
    tokens.append(Token("end", "", len(src)))
    return tokens


# --- AST --------------------------------------------------------------------------------
@dataclass(frozen=True)
class Lit:
    value: Any


@dataclass(frozen=True)
class Ref:
    name: str


@dataclass(frozen=True)
class Unary:
    op: str
    operand: Any


@dataclass(frozen=True)
class Binary:
    op: str
    left: Any
    right: Any


@dataclass(frozen=True)
class Call:
    name: str
    args: tuple[Any, ...]


class _Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.toks = tokens
        self.i = 0
        self.depth = 0

    @property
    def cur(self) -> Token:
        return self.toks[self.i]

    def eat(self, kind: str, text: str | None = None) -> Token:
        tok = self.cur
        if tok.kind != kind or (text is not None and tok.text != text):
            want = text or kind
            raise RuleSyntaxError(f"expected {want!r} at {tok.pos}, found {tok.text or 'end'!r}")
        self.i += 1
        return tok

    def accept(self, kind: str, *texts: str) -> Token | None:
        tok = self.cur
        if tok.kind == kind and (not texts or tok.text in texts):
            self.i += 1
            return tok
        return None

    def parse(self) -> Any:
        node = self.or_expr()
        if self.cur.kind != "end":
            raise RuleSyntaxError(f"unexpected {self.cur.text!r} at {self.cur.pos}")
        return node

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise RuleSyntaxError("rule is nested too deeply")

    def or_expr(self) -> Any:
        left = self.and_expr()
        while self.accept("kw", "or"):
            left = Binary("or", left, self.and_expr())
        return left

    def and_expr(self) -> Any:
        left = self.not_expr()
        while self.accept("kw", "and"):
            left = Binary("and", left, self.not_expr())
        return left

    def not_expr(self) -> Any:
        if self.accept("kw", "not"):
            self._enter()
            try:
                return Unary("not", self.not_expr())
            finally:
                self.depth -= 1
        return self.comparison()

    def comparison(self) -> Any:
        left = self.additive()
        tok = self.accept("op", "==", "!=", "<", "<=", ">", ">=")
        if tok:
            return Binary(tok.text, left, self.additive())
        return left

    def additive(self) -> Any:
        left = self.term()
        while tok := self.accept("op", "+", "-"):
            left = Binary(tok.text, left, self.term())
        return left

    def term(self) -> Any:
        left = self.unary()
        while tok := self.accept("op", "*", "/", "%"):
            left = Binary(tok.text, left, self.unary())
        return left

    def unary(self) -> Any:
        if self.accept("op", "-"):
            self._enter()
            try:
                return Unary("neg", self.unary())
            finally:
                self.depth -= 1
        return self.primary()

    def primary(self) -> Any:
        tok = self.cur
        if tok.kind == "num":
            self.i += 1
            return Lit(float(tok.text) if "." in tok.text else int(tok.text))
        if tok.kind == "str":
            self.i += 1
            return Lit(_unescape(tok.text[1:-1]))
        if tok.kind == "kw" and tok.text in ("true", "false", "null"):
            self.i += 1
            return Lit({"true": True, "false": False, "null": None}[tok.text])
        if tok.kind == "id":
            self.i += 1
            if self.accept("op", "("):
                args: list[Any] = []
                if not self.accept("op", ")"):
                    args.append(self.or_expr())
                    while self.accept("op", ","):
                        args.append(self.or_expr())
                    self.eat("op", ")")
                return Call(tok.text, tuple(args))
            return Ref(tok.text)
        if self.accept("op", "("):
            self._enter()
            try:
                node = self.or_expr()
            finally:
                self.depth -= 1
            self.eat("op", ")")
            return node
        raise RuleSyntaxError(f"unexpected {tok.text or 'end of rule'!r} at {tok.pos}")


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), text)


# --- functions --------------------------------------------------------------------------
def _need(value: Any) -> Any:
    if value is None:
        raise NullOperand("null operand")
    return value


def _days_between(a: Any, b: Any) -> float:
    a, b = _need(a), _need(b)
    da = a if isinstance(a, datetime) else datetime(a.year, a.month, a.day)
    db = b if isinstance(b, datetime) else datetime(b.year, b.month, b.day)
    if (da.tzinfo is None) != (db.tzinfo is None):
        da = da.replace(tzinfo=da.tzinfo or timezone.utc)
        db = db.replace(tzinfo=db.tzinfo or timezone.utc)
    return (da - db).total_seconds() / 86400.0


def _round(x: Any, n: Any = 0) -> Any:
    return round(_need(x)) if int(n) == 0 else round(_need(x), int(n))


FUNCTIONS: dict[str, tuple[int, int, Callable[..., Any]]] = {
    # name: (min_args, max_args, impl)
    "len": (1, 1, lambda s: len(_need(s))),
    "abs": (1, 1, lambda x: abs(_need(x))),
    "lower": (1, 1, lambda s: _need(s).lower()),
    "upper": (1, 1, lambda s: _need(s).upper()),
    "trim": (1, 1, lambda s: _need(s).strip()),
    "round": (1, 2, _round),
    "min": (2, 2, lambda a, b: min(_need(a), _need(b))),
    "max": (2, 2, lambda a, b: max(_need(a), _need(b))),
    "contains": (2, 2, lambda s, sub: _need(sub) in _need(s)),
    "startswith": (2, 2, lambda s, p: _need(s).startswith(_need(p))),
    "endswith": (2, 2, lambda s, p: _need(s).endswith(_need(p))),
    "is_null": (1, 1, lambda x: x is None),
    "coalesce": (1, 8, lambda *xs: next((x for x in xs if x is not None), None)),
    "date": (1, 1, lambda s: date.fromisoformat(_need(s))),
    "datetime": (1, 1, lambda s: datetime.fromisoformat(_need(s))),
    "days_between": (2, 2, _days_between),
}


# --- interpreter ------------------------------------------------------------------------
_CMP: dict[str, Callable[[Any, Any], bool]] = {
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
}


def _eval(node: Any, row: dict[str, Any]) -> Any:
    if isinstance(node, Lit):
        return node.value
    if isinstance(node, Ref):
        if node.name not in row:
            raise RuleEvalError(f"unknown field {node.name!r}")
        return row[node.name]
    if isinstance(node, Unary):
        if node.op == "not":
            return not _truthy(_eval(node.operand, row))
        operand = _need(_eval(node.operand, row))
        try:
            return -operand
        except TypeError as exc:
            raise RuleEvalError(f"cannot negate {type(operand).__name__}") from exc
    if isinstance(node, Binary):
        return _eval_binary(node, row)
    if isinstance(node, Call):
        _, _, fn = FUNCTIONS[node.name]
        args = [_eval(a, row) for a in node.args]
        try:
            return fn(*args)
        except (TypeError, ValueError, AttributeError, OverflowError) as exc:
            # e.g. len(5), lower(3), date('not a date'): a data problem, not a crash
            kinds = [type(a).__name__ for a in args]
            raise RuleEvalError(f"{node.name}() cannot be applied to {kinds}: {exc}") from exc
    raise RuleEvalError(f"unsupported node {node!r}")  # pragma: no cover


def _truthy(value: Any) -> bool:
    return bool(_need(value))


def _eval_binary(node: Binary, row: dict[str, Any]) -> Any:
    op = node.op
    if op in ("and", "or"):
        # Three-valued short-circuit: a null on one side is "unknown", not an error, if the
        # other side decides the result.
        results: list[bool | None] = []
        for side in (node.left, node.right):
            try:
                value = _eval(side, row)
            except NullOperand:
                results.append(None)
            else:
                results.append(None if value is None else bool(value))
        a, b = results
        if op == "and":
            if a is False or b is False:
                return False
            if a is None or b is None:
                raise NullOperand("unknown")
            return True
        if a is True or b is True:
            return True
        if a is None or b is None:
            raise NullOperand("unknown")
        return False
    left, right = _need(_eval(node.left, row)), _need(_eval(node.right, row))
    try:
        if op in _CMP:
            return _CMP[op](left, right)
        if op == "+":
            return left + right
        if op == "-":
            return left - right
        if op == "*":
            return left * right
        if op == "/":
            return left / right
        if op == "%":
            return left % right
    except ZeroDivisionError as exc:
        raise RuleEvalError("division by zero") from exc
    except (OverflowError, ValueError) as exc:
        raise RuleEvalError(f"cannot apply {op!r}: {exc}") from exc
    except TypeError as exc:
        raise RuleEvalError(f"cannot apply {op!r} to {type(left).__name__} and {type(right).__name__}") from exc
    raise RuleEvalError(f"unknown operator {op!r}")  # pragma: no cover


def _validate(node: Any) -> None:
    if isinstance(node, Call):
        spec = FUNCTIONS.get(node.name)
        if spec is None:
            raise RuleSyntaxError(f"unknown function {node.name!r}")
        if not spec[0] <= len(node.args) <= spec[1]:
            raise RuleSyntaxError(f"{node.name}() takes {spec[0]}..{spec[1]} arguments, got {len(node.args)}")
        for a in node.args:
            _validate(a)
    elif isinstance(node, Unary):
        _validate(node.operand)
    elif isinstance(node, Binary):
        _validate(node.left)
        _validate(node.right)


def _refs(node: Any, acc: set[str]) -> None:
    if isinstance(node, Ref):
        acc.add(node.name)
    elif isinstance(node, Unary):
        _refs(node.operand, acc)
    elif isinstance(node, Binary):
        _refs(node.left, acc)
        _refs(node.right, acc)
    elif isinstance(node, Call):
        for a in node.args:
            _refs(a, acc)


@dataclass(frozen=True)
class Rule:
    source: str
    ast: Any
    fields: frozenset[str]

    def evaluate(self, row: dict[str, Any]) -> bool | None:
        """True/False for pass/fail, ``None`` when a null made the rule inapplicable."""
        try:
            return bool(_eval(self.ast, row))
        except NullOperand:
            return None


def compile_rule(source: str) -> Rule:
    ast = _Parser(tokenize(source)).parse()
    _validate(ast)
    names: set[str] = set()
    _refs(ast, names)
    return Rule(source=source, ast=ast, fields=frozenset(names))


def is_finite(x: float) -> bool:
    return not (math.isnan(x) or math.isinf(x))
