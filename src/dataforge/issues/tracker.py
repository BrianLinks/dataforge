"""Issue lifecycle: auto-open on unhealthy metrics, dedupe, assign, resolve, measure response."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from dataforge.checks.base import MetricResult
from dataforge.errors import DataForgeError
from dataforge.store import Store

SYSTEM_USER = "system:auto"


class IssueError(DataForgeError):
    pass


@dataclass(frozen=True)
class SyncSummary:
    opened: int
    refreshed: int
    auto_resolved: int
    opened_metrics: tuple[str, ...] = ()
    resolved_metrics: tuple[str, ...] = ()


def sync_issues(store: Store, dataset: str, run_id: str, metrics: list[MetricResult],
                now: str, auto_resolve: bool = True) -> SyncSummary:
    """Reconcile a run's metrics with the issue table. Safe to call repeatedly."""
    opened = refreshed = resolved = 0
    opened_ids: list[str] = []
    resolved_ids: list[str] = []
    with store.conn:
        for m in metrics:
            row = store.conn.execute(
                "SELECT id, last_seen_run FROM issues WHERE dataset=? AND metric_id=? AND status='open'",
                (dataset, m.metric_id)).fetchone()
            if not m.healthy:
                if row is None:
                    store.conn.execute(
                        "INSERT INTO issues(dataset, metric_id, family, title, opened_run, opened_at,"
                        " last_seen_run) VALUES (?,?,?,?,?,?,?)",
                        (dataset, m.metric_id, m.family, _title(m), run_id, now, run_id))
                    opened += 1
                    opened_ids.append(m.metric_id)
                elif row["last_seen_run"] != run_id:
                    store.conn.execute("UPDATE issues SET last_seen_run=? WHERE id=?", (run_id, row["id"]))
                    refreshed += 1
            elif row is not None and auto_resolve:
                store.conn.execute(
                    "UPDATE issues SET status='resolved', resolved_at=?, resolved_by=?, last_seen_run=?"
                    " WHERE id=?", (now, SYSTEM_USER, run_id, row["id"]))
                resolved += 1
                resolved_ids.append(m.metric_id)
    return SyncSummary(opened, refreshed, resolved, tuple(opened_ids), tuple(resolved_ids))


def _title(m: MetricResult) -> str:
    return f"{m.family.replace('_', ' ')} issue on {m.column or 'dataset'}: {m.detail}"[:200]


def list_issues(store: Store, status: str | None = None, dataset: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM issues"
    args: list[str] = []
    where: list[str] = []
    if status:
        where.append("status = ?")
        args.append(status)
    if dataset:
        where.append("dataset = ?")
        args.append(dataset)
    if where:
        sql += " WHERE " + " AND ".join(where)
    return [dict(r) for r in store.conn.execute(sql + " ORDER BY id", args)]


def _get(store: Store, issue_id: int) -> dict[str, Any]:
    row = store.conn.execute("SELECT * FROM issues WHERE id=?", (issue_id,)).fetchone()
    if row is None:
        raise IssueError(f"no such issue: {issue_id}")
    return dict(row)


def assign(store: Store, issue_id: int, user: str) -> None:
    issue = _get(store, issue_id)
    if issue["status"] != "open":
        raise IssueError(f"issue {issue_id} is {issue['status']}; only open issues can be assigned")
    with store.conn:
        store.conn.execute("UPDATE issues SET assignee=?, interactions=interactions+1 WHERE id=?",
                           (user, issue_id))


def comment(store: Store, issue_id: int) -> None:
    """Record an interaction (acknowledgement, comment) without changing state."""
    _get(store, issue_id)
    with store.conn:
        store.conn.execute("UPDATE issues SET interactions=interactions+1 WHERE id=?", (issue_id,))


def resolve(store: Store, issue_id: int, user: str, now: str) -> None:
    issue = _get(store, issue_id)
    if issue["status"] == "resolved":
        raise IssueError(f"issue {issue_id} is already resolved")
    with store.conn:
        store.conn.execute(
            "UPDATE issues SET status='resolved', resolved_at=?, resolved_by=?,"
            " interactions=interactions+1 WHERE id=?", (now, user, issue_id))


def _hours(start: str, end: str) -> float:
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 3600


def response_stats(store: Store) -> dict[str, Any]:
    """Numbers behind the 'Issue response' dashboard panel."""
    issues = list_issues(store)
    closed_by_user: dict[str, int] = {}
    durations: list[float] = []
    for i in issues:
        if i["status"] != "resolved":
            continue
        durations.append(_hours(i["opened_at"], i["resolved_at"]))
        if i["resolved_by"] != SYSTEM_USER:
            closed_by_user[i["resolved_by"]] = closed_by_user.get(i["resolved_by"], 0) + 1
    interacted = sum(1 for i in issues if i["interactions"] > 0 or i["resolved_by"] not in (None, SYSTEM_USER))
    return {
        "total": len(issues),
        "open": sum(1 for i in issues if i["status"] == "open"),
        "closed": sum(1 for i in issues if i["status"] == "resolved"),
        "closed_by_user": dict(sorted(closed_by_user.items(), key=lambda kv: (-kv[1], kv[0]))),
        "avg_hours_to_resolve": (sum(durations) / len(durations)) if durations else None,
        "pct_interacted": (interacted / len(issues)) if issues else None,
    }
