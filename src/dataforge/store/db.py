"""SQLite run store: datasets, runs, metrics, baselines and (via the issues package) issues.

All writes for a run happen in one transaction, and run ids are derived from the inputs, so
re-recording the same run is a no-op. SQL uses bound parameters exclusively.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dataforge.checks.base import MetricResult
from dataforge.checks.distribution import AnyProfile, CategoryProfile, Profile

MIGRATIONS: list[tuple[int, str]] = [
    (1, """
        CREATE TABLE datasets (
            name TEXT PRIMARY KEY, schema_version INTEGER NOT NULL,
            columns_total INTEGER NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE runs (
            run_id TEXT PRIMARY KEY, dataset TEXT NOT NULL, input_hash TEXT NOT NULL,
            config_hash TEXT NOT NULL, started_at TEXT NOT NULL, status TEXT NOT NULL,
            rows_total INTEGER NOT NULL DEFAULT 0, rows_quarantined INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '');
        CREATE INDEX idx_runs_dataset ON runs(dataset, started_at);
        CREATE TABLE metrics (
            run_id TEXT NOT NULL REFERENCES runs(run_id), metric_id TEXT NOT NULL,
            family TEXT NOT NULL, column_name TEXT, total INTEGER NOT NULL,
            failures INTEGER NOT NULL, healthy INTEGER NOT NULL, value REAL,
            detail TEXT NOT NULL DEFAULT '', covers TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (run_id, metric_id));
        CREATE TABLE baselines (
            dataset TEXT NOT NULL, column_name TEXT NOT NULL, profile_json TEXT NOT NULL,
            PRIMARY KEY (dataset, column_name));
    """),
    (2, """
        CREATE TABLE issues (
            id INTEGER PRIMARY KEY AUTOINCREMENT, dataset TEXT NOT NULL, metric_id TEXT NOT NULL,
            family TEXT NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
            assignee TEXT, opened_run TEXT NOT NULL, opened_at TEXT NOT NULL,
            last_seen_run TEXT NOT NULL, resolved_at TEXT, resolved_by TEXT,
            interactions INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX idx_issues_metric ON issues(dataset, metric_id, status);
    """),
]


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    dataset: str
    input_hash: str
    config_hash: str
    started_at: str
    status: str  # success | failed
    rows_total: int = 0
    rows_quarantined: int = 0
    error: str = ""
    schema_version: int = 1
    columns_total: int = 0


def make_run_id(dataset: str, input_hash: str, config_hash: str, salt: str = "") -> str:
    material = "\x1f".join([dataset, input_hash, config_hash, salt])
    return hashlib.sha256(material.encode()).hexdigest()[:16]


def stable_hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


class Store:
    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.migrate()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- migrations ----------------------------------------------------------------------
    def migrate(self) -> int:
        self.conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)")
        applied = {r[0] for r in self.conn.execute("SELECT version FROM schema_migrations")}
        for version, sql in MIGRATIONS:
            if version in applied:
                continue
            with self.conn:  # each migration is atomic with its version stamp
                for statement in filter(None, (s.strip() for s in sql.split(";"))):
                    self.conn.execute(statement)
                self.conn.execute("INSERT INTO schema_migrations(version) VALUES (?)", (version,))
        return self.version()

    def version(self) -> int:
        row = self.conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        return int(row[0] or 0)

    # -- runs ----------------------------------------------------------------------------
    def run_exists(self, run_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone() is not None

    def record_run(self, run: RunRecord, metrics: Iterable[MetricResult] = (),
                   new_profiles: dict[str, AnyProfile] | None = None) -> bool:
        """Persist a run atomically. Returns False (and writes nothing) if it already exists."""
        if self.run_exists(run.run_id):
            return False
        with self.conn:
            self.conn.execute(
                "INSERT INTO runs(run_id, dataset, input_hash, config_hash, started_at, status,"
                " rows_total, rows_quarantined, error) VALUES (?,?,?,?,?,?,?,?,?)",
                (run.run_id, run.dataset, run.input_hash, run.config_hash, run.started_at,
                 run.status, run.rows_total, run.rows_quarantined, run.error))
            self.conn.execute(
                "INSERT INTO datasets(name, schema_version, columns_total, updated_at) VALUES (?,?,?,?)"
                " ON CONFLICT(name) DO UPDATE SET schema_version=excluded.schema_version,"
                " columns_total=excluded.columns_total, updated_at=excluded.updated_at",
                (run.dataset, run.schema_version, run.columns_total, run.started_at))
            self.conn.executemany(
                "INSERT INTO metrics(run_id, metric_id, family, column_name, total, failures,"
                " healthy, value, detail, covers) VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(run.run_id, m.metric_id, m.family, m.column, m.total, m.failures,
                  int(m.healthy), m.value, m.detail, ",".join(m.covers)) for m in metrics])
            for column, profile in (new_profiles or {}).items():
                self.conn.execute(
                    "INSERT OR REPLACE INTO baselines(dataset, column_name, profile_json) VALUES (?,?,?)",
                    (run.dataset, column, json.dumps(profile.to_dict())))
        return True

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def runs(self, dataset: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM runs"
        args: tuple[str, ...] = ()
        if dataset:
            sql, args = sql + " WHERE dataset = ?", (dataset,)
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY started_at, run_id", args)]

    def metrics_for_run(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM metrics WHERE run_id = ? ORDER BY metric_id", (run_id,))
        return [dict(r) for r in rows]

    def all_metrics(self) -> list[dict[str, Any]]:
        """Every metric joined with its run's dataset, status and timestamp (for scoring)."""
        rows = self.conn.execute(
            "SELECT m.*, r.dataset, r.started_at, r.status FROM metrics m"
            " JOIN runs r ON r.run_id = m.run_id ORDER BY r.started_at, m.metric_id")
        return [dict(r) for r in rows]

    def datasets(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM datasets ORDER BY name")]

    def last_success_rows(self, dataset: str) -> int | None:
        """Row count of the dataset's most recent successful run (``None`` if it has never succeeded)."""
        row = self.conn.execute(
            "SELECT rows_total FROM runs WHERE dataset = ? AND status = 'success'"
            " ORDER BY started_at DESC, run_id DESC LIMIT 1", (dataset,)).fetchone()
        return int(row[0]) if row else None

    def last_healthy_volume_rows(self, dataset: str) -> int | None:
        """Row count of the most recent successful run whose volume metric was healthy, if any."""
        row = self.conn.execute(
            "SELECT r.rows_total FROM runs r JOIN metrics m ON m.run_id = r.run_id"
            " WHERE r.dataset = ? AND r.status = 'success' AND m.column_name = '_rows' AND m.healthy = 1"
            " ORDER BY r.started_at DESC, r.run_id DESC LIMIT 1", (dataset,)).fetchone()
        return int(row[0]) if row else None

    def latest_success_run_ids(self) -> dict[str, str]:
        rows = self.conn.execute(
            "SELECT dataset, run_id FROM runs r WHERE status = 'success' AND started_at ="
            " (SELECT MAX(started_at) FROM runs WHERE dataset = r.dataset AND status = 'success')"
            " ORDER BY dataset, run_id")
        out: dict[str, str] = {}
        for r in rows:
            out[r["dataset"]] = r["run_id"]  # ties resolve to the last run_id, deterministically
        return out

    # -- baselines -----------------------------------------------------------------------
    def get_baselines(self, dataset: str) -> dict[str, AnyProfile]:
        rows = self.conn.execute(
            "SELECT column_name, profile_json FROM baselines WHERE dataset = ?", (dataset,))
        out: dict[str, AnyProfile] = {}
        for r in rows:
            raw = json.loads(r["profile_json"])
            out[r["column_name"]] = (CategoryProfile.from_dict(raw) if raw.get("kind") == "categorical"
                                     else Profile.from_dict(raw))
        return out
