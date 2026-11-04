"""Seeded generator of realistic, deliberately messy order data for tests and demos.

Identical arguments always yield byte-identical files, so generated fixtures never need to be
committed.
"""
from __future__ import annotations

import csv
import json
import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

STATUSES = ("new", "paid", "shipped", "void")
EMAIL_DOMAINS = ("example.com", "mail.test", "corp.io")

ORDERS_SCHEMA: dict[str, Any] = {
    "name": "orders", "version": 1, "primary_key": ["order_id"],
    "fields": [
        {"name": "order_id", "type": "integer", "nullable": False, "unique": True, "min": 1},
        {"name": "email", "type": "string", "pattern": r"[^@\s]+@[^@\s]+\.\w+"},
        {"name": "amount", "type": "float", "min": 0, "max": 10000},
        {"name": "status", "type": "string", "enum": list(STATUSES)},
        {"name": "created_at", "type": "datetime", "nullable": False},
        {"name": "shipped_at", "type": "datetime"},
    ],
    "rules": ["shipped_at >= created_at"],
}


@dataclass(frozen=True)
class GenSpec:
    rows: int = 1000
    seed: int = 42
    null_rate: float = 0.02
    invalid_rate: float = 0.02
    duplicate_rate: float = 0.01
    ragged_rate: float = 0.0       # CSV rows with the wrong column count
    amount_mean: float = 120.0     # shift this between runs to simulate drift
    amount_sd: float = 25.0
    end: datetime = datetime(2026, 10, 17, 8, 0, 0)
    span_hours: int = 72


def generate(spec: GenSpec) -> list[dict[str, object]]:
    rng = random.Random(spec.seed)
    start = spec.end - timedelta(hours=spec.span_hours)
    rows: list[dict[str, object]] = []
    for i in range(1, spec.rows + 1):
        created = start + timedelta(seconds=rng.randrange(spec.span_hours * 3600))
        shipped = created + timedelta(hours=rng.randint(1, 48)) if rng.random() < 0.7 else None
        row: dict[str, object] = {
            "order_id": i,
            "email": f"user{rng.randint(1, 9999)}@{rng.choice(EMAIL_DOMAINS)}",
            "amount": round(max(0.0, rng.gauss(spec.amount_mean, spec.amount_sd)), 2),
            "status": rng.choice(STATUSES),
            "created_at": created.isoformat(),
            "shipped_at": shipped.isoformat() if shipped else "",
        }
        _corrupt(rng, row, spec)
        rows.append(row)
    for _ in range(int(spec.rows * spec.duplicate_rate)):
        victim = rng.randrange(len(rows))
        rows[rng.randrange(len(rows))]["order_id"] = rows[victim]["order_id"]
    return rows


def _corrupt(rng: random.Random, row: dict[str, object], spec: GenSpec) -> None:
    for col in ("email", "amount", "status", "shipped_at"):
        if rng.random() < spec.null_rate:
            row[col] = ""
    if rng.random() < spec.invalid_rate:
        kind = rng.choice(("neg_amount", "bad_email", "bad_status", "text_amount", "time_travel"))
        if kind == "neg_amount":
            row["amount"] = -abs(float(str(row["amount"] or 1)))
        elif kind == "bad_email":
            row["email"] = "not-an-email"
        elif kind == "bad_status":
            row["status"] = "???"
        elif kind == "text_amount":
            row["amount"] = "twelve"
        elif row["shipped_at"]:
            row["shipped_at"] = (datetime.fromisoformat(str(row["created_at"])) - timedelta(hours=5)).isoformat()


def write_csv_file(path: str | Path, spec: GenSpec) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(spec.seed + 1)
    cols = [f["name"] for f in ORDERS_SCHEMA["fields"]]
    with open(p, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(cols)
        for row in generate(spec):
            cells = [row[c] for c in cols]
            if rng.random() < spec.ragged_rate:
                cells = cells[: rng.randint(1, len(cols) - 1)]
            writer.writerow(cells)
    return p


def write_jsonl_file(path: str | Path, spec: GenSpec) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as handle:
        for row in generate(spec):
            handle.write(json.dumps({k: (None if v == "" else v) for k, v in row.items()}, sort_keys=True) + "\n")
    return p


def write_project(directory: str | Path, spec: GenSpec, name: str = "orders") -> Path:
    """Create schema, data and a project config; return the config path."""
    d = Path(directory)
    (d / "schemas").mkdir(parents=True, exist_ok=True)
    schema = dict(ORDERS_SCHEMA, name=name)
    (d / "schemas" / f"{name}.json").write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
    write_csv_file(d / "data" / f"{name}.csv", spec)
    config = {
        "database": ".dataforge/dataforge.db", "output_dir": "out",
        "datasets": [{
            "name": name, "path": f"data/{name}.csv", "schema": f"schemas/{name}.json",
            "freshness": {"column": "created_at", "max_age_hours": 24},
            "distribution": {"columns": ["amount"]},
            "completeness": {"max_null_rate": 0.4},
            "validity": {"max_failure_rate": 0.05},
            "rules_max_failure_rate": 0.05,
            "volume": {"min_rows": 10, "max_change_pct": 50},
            "aggregates": [{"column": "amount", "stat": "mean", "min": 80, "max": 160}],
        }],
    }
    cfg = d / "dataforge.json"
    cfg.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return cfg
