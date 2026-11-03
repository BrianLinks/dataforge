"""Volume: is the number of rows plausible, and did it jump compared with earlier runs?

Absolute bounds (``min_rows``/``max_rows``) guard the *level*. ``max_change_pct`` guards *jumps*: the row
count is acceptable if it is within the limit of **either** the previous run **or** the last run whose volume
was healthy. That gives one alert when a feed halves, none when it recovers (it is back near the last healthy
level), and none repeated while it stays at the new level. A sustained shift therefore alerts once; use the
absolute bounds when the level itself matters.
"""
from __future__ import annotations

from dataforge.checks.base import MetricResult, RowContext, metric_id

VOLUME_COLUMN = "_rows"  # synthetic metric column, like "_run"; excluded from the freshness-coverage score


class VolumeCheck:
    def __init__(self, dataset: str, min_rows: float | None = None, max_rows: float | None = None,
                 max_change_pct: float | None = None, previous_rows: int | None = None,
                 baseline_rows: int | None = None) -> None:
        self.dataset = dataset
        self.min_rows, self.max_rows = min_rows, max_rows
        self.max_change_pct = max_change_pct
        self.previous_rows = previous_rows    # row count of the last successful run
        self.baseline_rows = baseline_rows    # row count of the last run whose volume was healthy
        self.rows = 0

    def observe(self, ctx: RowContext) -> None:
        self.rows += 1

    def _references(self) -> list[tuple[str, int, float]]:
        """(label, reference rows, change in percent) for every usable earlier run, de-duplicated."""
        refs: list[tuple[str, int, float]] = []
        seen: set[int] = set()
        for label, rows in (("previous run", self.previous_rows), ("last healthy run", self.baseline_rows)):
            if rows is not None and rows > 0 and rows not in seen:
                seen.add(rows)
                refs.append((label, rows, (self.rows - rows) / rows * 100))
        return refs

    def results(self) -> list[MetricResult]:
        problems: list[str] = []
        if self.min_rows is not None and self.rows < self.min_rows:
            problems.append(f"below the minimum of {self.min_rows:g}")
        if self.max_rows is not None and self.rows > self.max_rows:
            problems.append(f"above the maximum of {self.max_rows:g}")
        detail = f"{self.rows} rows"
        refs = self._references()
        if refs:
            detail += ", " + ", ".join(f"{pct:+.1f}% vs the {label} ({rows} rows)" for label, rows, pct in refs)
            if self.max_change_pct is not None and min(abs(pct) for _, _, pct in refs) > self.max_change_pct:
                problems.append(f"changed by more than {self.max_change_pct:g}%")
        if problems:
            detail += "; " + "; ".join(problems)
        return [MetricResult(
            metric_id(self.dataset, "pipeline_reliability", VOLUME_COLUMN), "pipeline_reliability", VOLUME_COLUMN,
            1, 1 if problems else 0, not problems, float(self.rows), detail)]
