"""Distribution drift: PSI and KS against a stored baseline (standard library only)."""
from __future__ import annotations

import bisect
import math
import random
from dataclasses import dataclass
from typing import Any

from dataforge.checks.base import MetricResult, RowContext, metric_id
from dataforge.schema import Schema

BINS = 10
SAMPLE_CAP = 5000
EPS = 1e-4
PSI_ALERT = 0.2


@dataclass(frozen=True)
class Profile:
    """Baseline for one numeric column: decile edges, bin proportions and a quantile sketch."""

    n: int
    edges: tuple[float, ...]
    proportions: tuple[float, ...]
    quantiles: tuple[float, ...]  # 101 points, min..max
    mean: float
    stdev: float

    def to_dict(self) -> dict[str, Any]:
        return {"n": self.n, "edges": list(self.edges), "proportions": list(self.proportions),
                "quantiles": list(self.quantiles), "mean": self.mean, "stdev": self.stdev}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Profile:
        return cls(int(raw["n"]), tuple(raw["edges"]), tuple(raw["proportions"]),
                   tuple(raw["quantiles"]), float(raw["mean"]), float(raw["stdev"]))


def quantile(sorted_values: list[float], q: float) -> float:
    if not sorted_values:
        raise ValueError("no values")
    pos = q * (len(sorted_values) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def build_profile(values: list[float]) -> Profile:
    if not values:
        raise ValueError("cannot profile an empty column")
    ordered = sorted(values)
    edges: list[float] = []
    for i in range(1, BINS):
        edge = quantile(ordered, i / BINS)
        if not edges or edge > edges[-1]:
            edges.append(edge)
    if ordered[0] == ordered[-1]:
        # Constant column: split around the single value so any other value registers as drift.
        edges = [ordered[0], math.nextafter(ordered[0], math.inf)]
    props = _proportions(ordered, edges)
    n = len(ordered)
    mean = sum(ordered) / n
    var = sum((v - mean) ** 2 for v in ordered) / n
    sketch = tuple(quantile(ordered, i / 100) for i in range(101))
    return Profile(n, tuple(edges), tuple(props), sketch, mean, math.sqrt(var))


def _proportions(values: list[float], edges: list[float] | tuple[float, ...]) -> list[float]:
    counts = [0] * (len(edges) + 1)
    for v in values:
        counts[bisect.bisect_right(edges, v)] += 1
    total = len(values)
    return [c / total for c in counts]


def psi(profile: Profile, values: list[float]) -> float:
    if not values:
        return 0.0
    actual = _proportions(values, profile.edges)
    score = 0.0
    for e, a in zip(profile.proportions, actual):
        e, a = max(e, EPS), max(a, EPS)
        score += (a - e) * math.log(a / e)
    return score


def ks_statistic(profile: Profile, values: list[float]) -> float:
    """Two-sample KS distance between the baseline quantile sketch and ``values``."""
    if not values:
        return 0.0
    base = list(profile.quantiles)
    cur = sorted(values)
    points = sorted(set(base) | set(cur))
    worst = 0.0
    for x in points:
        fb = bisect.bisect_right(base, x) / len(base)
        fc = bisect.bisect_right(cur, x) / len(cur)
        worst = max(worst, abs(fb - fc))
    return worst


class DistributionCheck:
    def __init__(self, dataset: str, schema: Schema, baselines: dict[str, Profile],
                 columns: list[str] | None = None, seed: int = 7, psi_alert: float = PSI_ALERT) -> None:
        numeric = [f.name for f in schema.fields if f.type in ("integer", "float")]
        self.columns = [c for c in (columns if columns is not None else numeric) if c in numeric]
        self.dataset = dataset
        self.baselines = baselines
        self.psi_alert = psi_alert
        self.rng = random.Random(seed)
        self.reservoirs: dict[str, list[float]] = {c: [] for c in self.columns}
        self.seen = {c: 0 for c in self.columns}
        self.new_profiles: dict[str, Profile] = {}

    def observe(self, ctx: RowContext) -> None:
        for col in self.columns:
            value = ctx.typed.get(col)
            if value is None:
                continue
            self.seen[col] += 1
            pool = self.reservoirs[col]
            if len(pool) < SAMPLE_CAP:
                pool.append(float(value))
            else:  # reservoir sampling keeps a uniform, seeded sample
                j = self.rng.randrange(self.seen[col])
                if j < SAMPLE_CAP:
                    pool[j] = float(value)

    def results(self) -> list[MetricResult]:
        out = []
        for col in self.columns:
            sample = self.reservoirs[col]
            mid = metric_id(self.dataset, "distribution", col)
            if not sample:
                out.append(MetricResult(mid, "distribution", col, 0, 0, True, None, "no numeric values"))
                continue
            baseline = self.baselines.get(col)
            if baseline is None:
                self.new_profiles[col] = build_profile(sample)
                out.append(MetricResult(mid, "distribution", col, len(sample), 0, True, 0.0,
                                        "baseline established from this run"))
                continue
            score, ks = psi(baseline, sample), ks_statistic(baseline, sample)
            drifted = score > self.psi_alert
            out.append(MetricResult(
                mid, "distribution", col, 1, 1 if drifted else 0, not drifted, score,
                f"PSI={score:.3f} KS={ks:.3f} (alert > {self.psi_alert})"))
        return out
