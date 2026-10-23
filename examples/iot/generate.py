"""Generate the IoT example: a device registry plus JSONL sensor readings with planted defects.

    python examples/iot/generate.py examples/iot/data [--seed 5]

All defects are planted on disjoint rows, so the returned counts are exact. ``generate`` returns
them for tests.
"""
from __future__ import annotations

import argparse
import csv
import json
import random
from datetime import datetime, timedelta
from pathlib import Path

END = datetime(2026, 10, 17, 8, 0, 0)
SITES = ("nairobi", "mombasa", "kisumu")
MODELS = ("th-100", "th-200")


def generate(directory: str | Path, seed: int = 5, devices: int = 20, hours: int = 30,
             stale_devices: int = 3) -> dict[str, int]:
    rng = random.Random(seed)
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    ids = [f"dev-{i:03d}" for i in range(1, devices + 1)]
    with open(out / "devices.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["device_id", "site", "model"])
        for device in ids:
            writer.writerow([device, rng.choice(SITES), rng.choice(MODELS)])

    silent = set(rng.sample(ids, stale_devices))   # these stop reporting 40-60 hours before END
    rows: list[dict[str, object]] = []
    for device in ids:
        last = END - timedelta(hours=rng.randint(40, 60)) if device in silent else END
        base_temp, base_hum = rng.uniform(18, 28), rng.uniform(40, 65)
        for h in range(hours):
            ts = last - timedelta(hours=h)
            battery = round(max(5.0, 100 - h * 0.8 - rng.uniform(0, 3)), 1)
            rows.append({
                "device_id": device, "ts": ts.isoformat(),
                "temperature": round(base_temp + rng.gauss(0, 1.2), 2),
                "humidity": round(min(100.0, max(0.0, base_hum + rng.gauss(0, 4))), 1),
                "battery": battery, "status": "low_battery" if battery < 20 else "ok",
            })
    rows.sort(key=lambda r: (str(r["ts"]), str(r["device_id"])))

    # Plant defects on disjoint, recent rows of healthy devices (so ghost ids stay "fresh").
    eligible = [i for i, r in enumerate(rows)
                if r["device_id"] not in silent and datetime.fromisoformat(str(r["ts"])) > END - timedelta(hours=20)
                and r["status"] == "ok"]
    plan = {"temperature_spikes": 4, "null_humidity": 6, "orphan_device_ids": 2,
            "inconsistent_status": 3, "duplicate_readings": 3}
    picks = rng.sample(eligible, sum(plan.values()))
    cursor = 0

    def take(n: int) -> list[int]:
        nonlocal cursor
        chosen = picks[cursor:cursor + n]
        cursor += n
        return chosen

    for i in take(plan["temperature_spikes"]):
        rows[i]["temperature"] = round(rng.uniform(95, 140), 2)       # out of range
    for i in take(plan["null_humidity"]):
        rows[i]["humidity"] = None
    for k, i in enumerate(take(plan["orphan_device_ids"]), 1):
        rows[i]["device_id"] = f"ghost-{k:02d}"                       # not in the registry
    for i in take(plan["inconsistent_status"]):
        rows[i]["status"] = "low_battery"                             # but battery is healthy
    extra = [dict(rows[i]) for i in take(plan["duplicate_readings"])]  # same (device_id, ts) twice
    rows.extend(extra)

    with open(out / "readings.jsonl", "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True) + "\n")
    return {"devices": devices, "readings": len(rows), "silent_devices": stale_devices, **plan}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory")
    parser.add_argument("--seed", type=int, default=5)
    args = parser.parse_args()
    for key, value in generate(args.directory, args.seed).items():
        print(f"{key:>22}: {value}")
