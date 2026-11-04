"""Run orchestration: ingest -> check -> score -> persist -> issues -> reports."""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dataforge.checks import (
    AggregateCheck,
    CompletenessCheck,
    DistributionCheck,
    FreshnessCheck,
    MetricResult,
    RuleCheck,
    UniquenessCheck,
    ValidityCheck,
    VolumeCheck,
    build_context,
    schema_conformance,
)
from dataforge.checks.base import Check, Violation
from dataforge.checks.distribution import AnyProfile
from dataforge.checks.referential import ReferenceCheck, load_reference_keys
from dataforge.config import DatasetConfig
from dataforge.errors import DataForgeError
from dataforge.fsutil import atomic_write_text
from dataforge.ingest import Quarantined, chunked, file_sha256, open_source
from dataforge.issues import SyncSummary, sync_issues
from dataforge.notify import Event, Notifier
from dataforge.scoring.scores import RUN_COLUMN
from dataforge.store import RunRecord, Store, make_run_id, stable_hash

MAX_ERROR_ROWS = 10_000


@dataclass
class RunOutcome:
    run_id: str
    dataset: str
    status: str  # success | failed | skipped
    rows_total: int = 0
    rows_quarantined: int = 0
    metrics: list[MetricResult] = field(default_factory=list)
    issues: SyncSummary = field(default_factory=lambda: SyncSummary(0, 0, 0))
    report_dir: Path | None = None
    error: str = ""
    notification_errors: list[str] = field(default_factory=list)

    @property
    def unhealthy(self) -> list[MetricResult]:
        return [m for m in self.metrics if not m.healthy and m.column != RUN_COLUMN]


def iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()


def build_checks(cfg: DatasetConfig, store: Store, now: datetime) -> list[Check]:
    schema = cfg.schema
    checks: list[Check] = [
        CompletenessCheck(cfg.name, schema, **cfg.completeness),
        UniquenessCheck(cfg.name, schema),
        ValidityCheck(cfg.name, schema, **cfg.validity),
        DistributionCheck(cfg.name, schema, store.get_baselines(cfg.name),
                          columns=cfg.distribution.get("columns"),
                          psi_alert=cfg.distribution.get("psi_alert", 0.2)),
    ]
    for ref in cfg.references:
        keys = load_reference_keys(ref["path"], ref["key"], schema.field(ref["column"]), ref["format"])
        checks.append(ReferenceCheck(cfg.name, ref["column"], f"{ref['path'].name}.{ref['key']}", keys,
                                     ref["max_failure_rate"]))
    if cfg.volume:
        checks.append(VolumeCheck(cfg.name, previous_rows=store.last_success_rows(cfg.name),
                                  baseline_rows=store.last_healthy_volume_rows(cfg.name), **cfg.volume))
    if cfg.aggregates:
        checks.append(AggregateCheck(cfg.name, schema, list(cfg.aggregates)))
    if cfg.freshness:
        checks.append(FreshnessCheck(cfg.name, schema, cfg.freshness["column"],
                                     cfg.freshness["max_age_hours"], now,
                                     group_by=cfg.freshness.get("group_by"),
                                     max_stale_rate=cfg.freshness.get("max_stale_rate", 0.0)))
    rules = {f"rule_{i}": src for i, src in enumerate(schema.rules, 1)}
    rules.update(cfg.rules)
    if rules:
        checks.append(RuleCheck(cfg.name, rules, cfg.rules_max_failure_rate))
    return checks


def run_dataset(cfg: DatasetConfig, store: Store, now: datetime, output_dir: Path,
                force: bool = False, auto_resolve: bool = True,
                notifier: Notifier | None = None) -> RunOutcome:
    started = iso(now)
    input_hash = file_sha256(cfg.path) if cfg.path.is_file() else "missing"
    config_hash = stable_hash({**cfg.fingerprint(), "reference_hashes": [
        file_sha256(r["path"]) if Path(r["path"]).is_file() else "missing" for r in cfg.references]})
    run_id = make_run_id(cfg.name, input_hash, config_hash, salt=started if force else "")
    if force:
        attempt = 1
        while store.run_exists(run_id):  # --force must always record a run, even within one second
            attempt += 1
            run_id = make_run_id(cfg.name, input_hash, config_hash, salt=f"{started}#{attempt}")
    if store.run_exists(run_id):
        prior = store.get_run(run_id) or {}
        return RunOutcome(run_id, cfg.name, "skipped", prior.get("rows_total", 0),
                          prior.get("rows_quarantined", 0))
    base = RunRecord(run_id, cfg.name, input_hash, config_hash, started, "success",
                     schema_version=cfg.schema.version, columns_total=len(cfg.schema.fields))
    try:
        metrics, rows, quarantined, new_profiles, errors = _execute(cfg, store, now)
    except DataForgeError as exc:
        failed = [MetricResult(f"{cfg.name}:pipeline_reliability:{RUN_COLUMN}", "pipeline_reliability",
                               RUN_COLUMN, 1, 1, False, None, f"run failed: {exc}")]
        store.record_run(replace(base, status="failed", error=str(exc)), [])
        summary = sync_issues(store, cfg.name, run_id, failed, started, auto_resolve)
        outcome = RunOutcome(run_id, cfg.name, "failed", metrics=failed, issues=summary, error=str(exc))
        _notify(notifier, outcome, started, [Event("run_failed", cfg.name, run_id, started, {"error": str(exc)})])
        return outcome
    store.record_run(replace(base, rows_total=rows, rows_quarantined=quarantined), metrics, new_profiles)
    summary = sync_issues(store, cfg.name, run_id, metrics, started, auto_resolve)
    outcome = RunOutcome(run_id, cfg.name, "success", rows, quarantined, metrics, summary)
    outcome.report_dir = write_reports(outcome, errors, output_dir / cfg.name, started)
    by_id = {m.metric_id: m for m in metrics}
    events = [Event("issue_opened", cfg.name, run_id, started,
                    {"metric_id": mid, "family": by_id[mid].family, "detail": by_id[mid].detail})
              for mid in summary.opened_metrics if mid in by_id]
    events += [Event("issue_resolved", cfg.name, run_id, started, {"metric_id": mid})
               for mid in summary.resolved_metrics]
    _notify(notifier, outcome, started, events)
    return outcome


def _notify(notifier: Notifier | None, outcome: RunOutcome, started: str, events: list[Event]) -> None:
    if notifier and events:
        outcome.notification_errors = notifier.emit(events)


def _execute(cfg: DatasetConfig, store: Store, now: datetime) -> tuple[
        list[MetricResult], int, int, dict[str, AnyProfile], list[dict[str, Any]]]:
    source = open_source(cfg.path, cfg.format, cfg.delimiter)
    checks = build_checks(cfg, store, now)
    errors: list[dict[str, Any]] = []
    for batch in chunked(source.records(), cfg.chunk_size):
        for rec in batch:
            if isinstance(rec, Quarantined):
                if len(errors) < MAX_ERROR_ROWS:
                    errors.append({"row": rec.index, "column": "", "code": "quarantined",
                                   "message": rec.reason, "value": rec.raw[:80]})
                continue
            ctx = build_context(cfg.schema, rec.index, rec.data)
            for check in checks:
                check.observe(ctx)
    metrics = [schema_conformance(cfg.name, cfg.schema, source.columns)]
    new_profiles: dict[str, AnyProfile] = {}
    for check in checks:
        metrics.extend(check.results())
        new_profiles.update(getattr(check, "new_profiles", {}))
    metrics.append(MetricResult(f"{cfg.name}:pipeline_reliability:{RUN_COLUMN}", "pipeline_reliability",
                                RUN_COLUMN, 1, 0, True, None, "run completed"))
    names = set(cfg.schema.field_names)
    for m in metrics:
        if not m.covers and m.column is not None and m.column in names:
            m.covers = (m.column,)
        for v in m.violations:
            if len(errors) < MAX_ERROR_ROWS:
                errors.append(v.to_dict() | {"metric_id": m.metric_id})
    errors.sort(key=lambda e: (e["row"], e["column"], e["code"]))
    return metrics, source.rows_read, source.rows_quarantined, new_profiles, errors


def _where(v: Violation) -> str:
    """Row-level findings point at a row; dataset-level ones (row 0) name the offending value."""
    return f"row {v.row}" if v.row else (v.value or v.column)


def explain(outcome: RunOutcome) -> list[str]:
    """Plain-language findings for every unhealthy metric."""
    lines = []
    for m in outcome.unhealthy:
        sample = "; ".join(f"{_where(v)}: {v.message}" for v in m.violations[:3])
        lines.append(f"[{m.family}] {m.column}: {m.detail}" + (f" — e.g. {sample}" if sample else ""))
    return lines


def write_reports(outcome: RunOutcome, errors: list[dict[str, Any]], out_dir: Path,
                  started: str) -> Path:
    healthy = sum(1 for m in outcome.metrics if m.healthy)
    report = {
        "dataset": outcome.dataset, "run_id": outcome.run_id, "started_at": started,
        "rows": outcome.rows_total, "quarantined": outcome.rows_quarantined,
        "summary": {"metrics": len(outcome.metrics), "healthy": healthy,
                    "unhealthy": len(outcome.metrics) - healthy},
        "findings": explain(outcome),
        "metrics": [m.to_dict() for m in outcome.metrics],
    }
    atomic_write_text(out_dir / "quality_report.json", json.dumps(report, indent=2, sort_keys=True) + "\n")
    import csv
    import io
    buf = io.StringIO()
    writer = csv.DictWriter(buf, ["row", "column", "code", "message", "value", "metric_id"],
                            extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(errors)
    atomic_write_text(out_dir / "row_errors.csv", buf.getvalue())
    return out_dir
