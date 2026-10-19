"""Machine-readable exports of the numbers behind the dashboard."""
from __future__ import annotations

import csv
import io
import json
from typing import Any

from dataforge.issues import list_issues
from dataforge.report.dashboard import dashboard_summary
from dataforge.store import Store

METRIC_COLUMNS = ["dataset", "run_id", "started_at", "metric_id", "family", "column", "total",
                  "failures", "healthy", "value", "detail"]


def latest_metrics(store: Store) -> list[dict[str, Any]]:
    latest = store.latest_success_run_ids()
    runs = {r["run_id"]: r for r in store.runs()}
    rows = []
    for dataset in sorted(latest):
        run = runs[latest[dataset]]
        for m in store.metrics_for_run(run["run_id"]):
            rows.append({"dataset": dataset, "run_id": run["run_id"], "started_at": run["started_at"],
                         "metric_id": m["metric_id"], "family": m["family"], "column": m["column_name"],
                         "total": m["total"], "failures": m["failures"], "healthy": bool(m["healthy"]),
                         "value": m["value"], "detail": m["detail"]})
    return rows


def export_json(store: Store) -> str:
    payload = {
        "summary": dashboard_summary(store),
        "metrics": latest_metrics(store),
        "issues": list_issues(store),
    }
    return json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n"


def export_metrics_csv(store: Store) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, METRIC_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(latest_metrics(store))
    return buf.getvalue()
