"""Scores behind the dashboard: coverage, reliability, metric health and their time series."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from dataforge.checks.base import FAMILIES
from dataforge.store import Store

RUN_COLUMN = "_run"  # synthetic metric recording whether the run itself succeeded
SYNTHETIC_COLUMNS = frozenset({RUN_COLUMN, "_rows"})  # never count toward freshness coverage


def _day(ts: str) -> str:
    return ts[:10]


def tables_monitored_series(store: Store) -> list[tuple[str, int]]:
    """Cumulative count of distinct datasets that have had a successful run, per day."""
    first_seen: dict[str, str] = {}
    for run in store.runs():
        if run["status"] == "success":
            first_seen.setdefault(run["dataset"], _day(run["started_at"]))
    days = sorted({_day(r["started_at"]) for r in store.runs()})
    return [(d, sum(1 for first in first_seen.values() if first <= d)) for d in days]


def coverage(store: Store) -> dict[str, Any]:
    """Share of columns (or datasets, for reliability) protected by each check family."""
    latest = store.latest_success_run_ids()
    columns = {d["name"]: d["columns_total"] for d in store.datasets() if d["name"] in latest}
    covered: dict[str, dict[str, set[str]]] = {fam: defaultdict(set) for fam in FAMILIES}
    for dataset, run_id in latest.items():
        for m in store.metrics_for_run(run_id):
            for col in filter(None, m["covers"].split(",")):
                covered[m["family"]][dataset].add(col)
            if m["family"] == "pipeline_reliability" and m["column_name"] not in SYNTHETIC_COLUMNS:
                covered[m["family"]][dataset].add("*")
    by_family: dict[str, float] = {}
    for fam in FAMILIES:
        if fam == "pipeline_reliability":
            by_family[fam] = (len(covered[fam]) / len(latest)) if latest else 0.0
            continue
        total = sum(columns.values())
        hit = sum(len(cols - {"*"}) for cols in covered[fam].values())
        by_family[fam] = min(1.0, hit / total) if total else 0.0
    overall = sum(by_family.values()) / len(FAMILIES)
    return {"tables": len(latest), "by_family": by_family, "overall": overall}


def reliability(store: Store) -> dict[str, Any]:
    """A run is reliable when it succeeded and none of its freshness metrics failed."""
    unhealthy_runs = {
        m["run_id"] for m in store.all_metrics()
        if m["family"] == "pipeline_reliability" and not m["healthy"]
    }
    per_day: dict[str, list[int]] = defaultdict(list)
    for run in store.runs():
        ok = run["status"] == "success" and run["run_id"] not in unhealthy_runs
        per_day[_day(run["started_at"])].append(1 if ok else 0)
    series = [(d, sum(v) / len(v)) for d, v in sorted(per_day.items())]
    return {"series": series, "score": series[-1][1] if series else None}


def metric_health(store: Store) -> list[dict[str, Any]]:
    """Per-family counts for the most recent successful run of every dataset."""
    latest = set(store.latest_success_run_ids().values())
    counts: dict[str, list[int]] = {fam: [0, 0] for fam in FAMILIES}
    for m in store.all_metrics():
        if m["run_id"] in latest:
            counts[m["family"]][0] += 1
            counts[m["family"]][1] += 0 if m["healthy"] else 1
    rows = []
    for fam in FAMILIES:
        total, bad = counts[fam]
        rows.append({"family": fam, "metrics": total, "issues": bad,
                     "pct_healthy": ((total - bad) / total) if total else None})
    return rows


def health_series(store: Store) -> dict[str, list[tuple[str, float]]]:
    """% healthy per family per day across every run recorded that day."""
    acc: dict[str, dict[str, list[int]]] = {fam: defaultdict(lambda: [0, 0]) for fam in FAMILIES}
    for m in store.all_metrics():
        cell = acc[m["family"]][_day(m["started_at"])]
        cell[0] += 1
        cell[1] += 1 if m["healthy"] else 0
    return {fam: [(d, c[1] / c[0]) for d, c in sorted(days.items())] for fam, days in acc.items()}
