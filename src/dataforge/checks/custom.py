"""Custom rules: DSL expressions evaluated per row."""
from __future__ import annotations

from dataforge.checks.base import MetricResult, RowContext, Violation, metric_id
from dataforge.checks.dsl import Rule, RuleEvalError, compile_rule


class RuleCheck:
    def __init__(self, dataset: str, rules: dict[str, str], max_failure_rate: float = 0.0) -> None:
        self.dataset = dataset
        self.rules: dict[str, Rule] = {name: compile_rule(src) for name, src in rules.items()}
        self.max_failure_rate = max_failure_rate
        self.evaluated = {n: 0 for n in rules}
        self.skipped = {n: 0 for n in rules}
        self.failed = {n: 0 for n in rules}
        self.samples: dict[str, list[Violation]] = {n: [] for n in rules}

    def observe(self, ctx: RowContext) -> None:
        for name, rule in self.rules.items():
            try:
                verdict = rule.evaluate(ctx.typed)
            except RuleEvalError as exc:
                self.evaluated[name] += 1
                self.failed[name] += 1
                self._sample(name, ctx.index, "rule_error", str(exc))
                continue
            if verdict is None:
                self.skipped[name] += 1
                continue
            self.evaluated[name] += 1
            if not verdict:
                self.failed[name] += 1
                self._sample(name, ctx.index, "rule_failed", rule.source)

    def _sample(self, name: str, row: int, code: str, message: str) -> None:
        if len(self.samples[name]) < 50:
            self.samples[name].append(Violation(row, name, code, message))

    def results(self) -> list[MetricResult]:
        out = []
        for name, rule in self.rules.items():
            total, bad = self.evaluated[name], self.failed[name]
            rate = bad / total if total else 0.0
            out.append(MetricResult(
                metric_id(self.dataset, "custom", name), "custom", name, total, bad,
                rate <= self.max_failure_rate, rate,
                f"{bad}/{total} failed, {self.skipped[name]} skipped (null); rule: {rule.source}",
                self.samples[name], covers=tuple(sorted(rule.fields))))
        return out
