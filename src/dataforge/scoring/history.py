"""Run history and per-metric trends, read straight from the run store."""
from __future__ import annotations

from typing import Any

from dataforge.store import Store

_BLOCKS = "▁▂▃▄▅▆▇█"


def run_history(store: Store, dataset: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """Most recent runs first, each with its healthy/total metric counts."""
    sql = (
        "SELECT r.run_id, r.dataset, r.started_at, r.status, r.rows_total, r.rows_quarantined, r.error,"
        " COUNT(m.metric_id) AS metrics, COALESCE(SUM(m.healthy), 0) AS healthy"
        " FROM runs r LEFT JOIN metrics m ON m.run_id = r.run_id"
    )
    args: list[Any] = []
    if dataset:
        sql += " WHERE r.dataset = ?"
        args.append(dataset)
    sql += " GROUP BY r.run_id ORDER BY r.started_at DESC, r.run_id DESC LIMIT ?"
    args.append(limit)
    return [dict(row) for row in store.conn.execute(sql, args)]


def metric_trend(store: Store, metric_id: str) -> list[dict[str, Any]]:
    """Oldest first: the metric's value and health in every run that produced it."""
    rows = store.conn.execute(
        "SELECT r.started_at, m.value, m.healthy, m.failures, m.total FROM metrics m"
        " JOIN runs r ON r.run_id = m.run_id WHERE m.metric_id = ? ORDER BY r.started_at, r.run_id",
        (metric_id,))
    return [dict(r) for r in rows]


def known_metric_ids(store: Store, dataset: str | None = None) -> list[str]:
    sql = "SELECT DISTINCT m.metric_id FROM metrics m"
    args: tuple[str, ...] = ()
    if dataset:
        sql += " JOIN runs r ON r.run_id = m.run_id WHERE r.dataset = ?"
        args = (dataset,)
    return [r[0] for r in store.conn.execute(sql + " ORDER BY m.metric_id", args)]


def sparkline(values: list[float | None]) -> str:
    """Unicode sparkline; ``None`` renders as a gap. Constant series render mid-height."""
    present = [v for v in values if v is not None]
    if not present:
        return ""
    lo, hi = min(present), max(present)
    out = []
    for v in values:
        if v is None:
            out.append(" ")
        elif hi == lo:
            out.append(_BLOCKS[3])
        else:
            out.append(_BLOCKS[round((v - lo) / (hi - lo) * (len(_BLOCKS) - 1))])
    return "".join(out)
