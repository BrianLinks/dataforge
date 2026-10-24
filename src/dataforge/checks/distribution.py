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
    for e, a in zip(profile.proportions, actual, strict=True):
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


OTHER = "__other__"
MAX_CATEGORIES = 50
TRACK_CAP = 500
LOW_CARDINALITY = 20  # integer columns with at most this many distinct values are treated as categories


@dataclass(frozen=True)
class CategoryProfile:
    """Baseline for a categorical column: category -> share of non-null values."""

    n: int
    categories: tuple[tuple[str, float], ...]  # sorted by name for stable serialisation

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "categorical", "n": self.n, "categories": dict(self.categories)}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CategoryProfile:
        return cls(int(raw["n"]), tuple(sorted((str(k), float(v)) for k, v in raw["categories"].items())))


def build_category_profile(counts: dict[str, int]) -> CategoryProfile:
    total = sum(counts.values())
    if total == 0:
        raise ValueError("cannot profile an empty column")
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    kept = dict(ranked[:MAX_CATEGORIES])
    rest = sum(c for _, c in ranked[MAX_CATEGORIES:])
    if rest:
        kept[OTHER] = kept.get(OTHER, 0) + rest
    return CategoryProfile(total, tuple(sorted((k, v / total) for k, v in kept.items())))


def category_psi(profile: CategoryProfile, counts: dict[str, int]) -> float:
    total = sum(counts.values())
    if total == 0:
        return 0.0
    base = dict(profile.categories)
    folded: dict[str, int] = {}
    for k, c in counts.items():
        key = k if k in base else OTHER  # unseen categories are pooled as "other"
        folded[key] = folded.get(key, 0) + c
    score = 0.0
    for key in set(base) | set(folded):
        e = max(base.get(key, 0.0), EPS)
        a = max(folded.get(key, 0) / total, EPS)
        score += (a - e) * math.log(a / e)
    return score


AnyProfile = Profile | CategoryProfile


class DistributionCheck:
    """Drift for numeric columns (PSI + KS) and categorical string columns (PSI)."""

    def __init__(self, dataset: str, schema: Schema, baselines: dict[str, AnyProfile],
                 columns: list[str] | None = None, seed: int = 7, psi_alert: float = PSI_ALERT) -> None:
        self.kinds: dict[str, str] = {}
        for f in schema.fields:
            if f.type in ("integer", "float"):
                self.kinds[f.name] = "numeric"
            elif f.type == "string" and (f.enum is not None or (columns is not None and f.name in columns)):
                self.kinds[f.name] = "categorical"
        wanted = columns if columns is not None else list(self.kinds)
        self.columns = [c for c in wanted if c in self.kinds]
        self.dataset = dataset
        self.baselines = baselines
        self.psi_alert = psi_alert
        self.rng = random.Random(seed)
        self.reservoirs: dict[str, list[float]] = {c: [] for c in self.columns if self.kinds[c] == "numeric"}
        self.integer_cols = {c for c in self.columns if schema.field(c).type == "integer"}
        self.counts: dict[str, dict[str, int]] = {
            c: {} for c in self.columns if self.kinds[c] == "categorical" or c in self.integer_cols}
        self.seen = {c: 0 for c in self.columns}
        self.new_profiles: dict[str, AnyProfile] = {}

    def observe(self, ctx: RowContext) -> None:
        for col in self.columns:
            value = ctx.typed.get(col)
            if value is None:
                continue
            self.seen[col] += 1
            if col in self.counts:  # category columns, and integer columns that may turn out to be codes
                bucket = self.counts[col]
                key = str(value) if str(value) in bucket or len(bucket) < TRACK_CAP else OTHER
                bucket[key] = bucket.get(key, 0) + 1
                if self.kinds[col] == "categorical":
                    continue
            pool = self.reservoirs[col]
            if len(pool) < SAMPLE_CAP:
                pool.append(float(value))
            else:  # reservoir sampling keeps a uniform, seeded sample
                j = self.rng.randrange(self.seen[col])
                if j < SAMPLE_CAP:
                    pool[j] = float(value)

    def _looks_like_codes(self, col: str) -> bool:
        """An integer column with few distinct values (status codes, ratings, flags) is categorical."""
        counts = self.counts.get(col, {})
        return col in self.integer_cols and OTHER not in counts and 0 < len(counts) <= LOW_CARDINALITY

    def results(self) -> list[MetricResult]:
        out = []
        for col in self.columns:
            mid = metric_id(self.dataset, "distribution", col)
            if self.seen[col] == 0:
                out.append(MetricResult(mid, "distribution", col, 0, 0, True, None, "no values"))
                continue
            baseline = self.baselines.get(col)
            wants_categories = self.kinds[col] == "categorical"
            # A baseline of either kind is valid for integer columns; anything else must match the column's kind.
            usable = baseline is not None and (col in self.integer_cols
                                               or isinstance(baseline, CategoryProfile) == wants_categories)
            if not usable:
                as_categories = wants_categories or self._looks_like_codes(col)
                self.new_profiles[col] = (build_category_profile(self.counts[col]) if as_categories
                                          else build_profile(self.reservoirs[col]))
                out.append(MetricResult(mid, "distribution", col, self.seen[col], 0, True, 0.0,
                                        "baseline established from this run"))
                continue
            if isinstance(baseline, CategoryProfile):
                score = category_psi(baseline, self.counts[col])
                detail = f"PSI={score:.3f} over {len(baseline.categories)} categories (alert > {self.psi_alert})"
            else:
                assert baseline is not None
                sample = self.reservoirs[col]
                score = psi(baseline, sample)
                detail = f"PSI={score:.3f} KS={ks_statistic(baseline, sample):.3f} (alert > {self.psi_alert})"
            drifted = score > self.psi_alert
            out.append(MetricResult(mid, "distribution", col, 1, 1 if drifted else 0, not drifted, score, detail,
                                    covers=(col,)))
        return out
