"""Generate two days of web-server access logs for the onboarding walkthrough.

    python examples/weblogs/generate.py examples/weblogs/data

Day 1 is healthy. Day 2 has a latency regression, a burst of 5xx errors and a new ``region`` column,
which is what DataForge should surface after a schema was inferred from day 1.
"""
from __future__ import annotations

import argparse
import csv
import random
from datetime import datetime, timedelta
from pathlib import Path

METHODS = ("GET", "POST", "PUT", "DELETE")
PATHS = tuple(f"/api/v1/{name}" for name in ("users", "orders", "items", "search", "health", "login", "export",
                                              "reports", "settings", "upload", "download", "metrics"))
AGENTS = ("curl/8.4", "Mozilla/5.0", "python-requests/2.31", "okhttp/4.12")
REGIONS = ("eu", "us", "ap")


def day_rows(day: int, seed: int, rows: int) -> list[dict[str, object]]:
    rng = random.Random(seed * 100 + day)
    start = datetime(2026, 10, 15 + day, 0, 0, 0)
    latency_mean = 120.0 if day == 1 else 260.0                 # regression on day 2
    error_rate = 0.01 if day == 1 else 0.18                     # 5xx burst on day 2
    out = []
    for i in range(rows):
        status = rng.choices((200, 201, 304, 404), (80, 6, 8, 6))[0]
        if rng.random() < error_rate:
            status = rng.choice((500, 502, 503))
        row: dict[str, object] = {
            "request_id": f"d{day}-{i:06d}",
            "ts": (start + timedelta(seconds=i * (86400 // rows))).isoformat(),
            "ip": f"10.{rng.randint(0, 3)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}",
            "method": rng.choices(METHODS, (70, 20, 6, 4))[0],
            "path": rng.choice(PATHS),
            "status": status,
            "bytes": max(0, int(rng.gauss(2400, 900))),
            "latency_ms": round(max(1.0, rng.gauss(latency_mean, latency_mean * 0.25)), 1),
            "user_agent": rng.choice(AGENTS),
        }
        if day == 2:
            row["region"] = rng.choice(REGIONS)
        out.append(row)
    return out


def generate(directory: str | Path, seed: int = 3, rows: int = 1200) -> dict[str, int]:
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    for day in (1, 2):
        data = day_rows(day, seed, rows)
        with open(out / f"access_day{day}.csv", "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, list(data[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(data)
    return {"rows_per_day": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory")
    parser.add_argument("--seed", type=int, default=3)
    args = parser.parse_args()
    print(generate(args.directory, args.seed))
