# IoT example

A device registry (`devices.csv`) and hourly sensor readings (`readings.jsonl`) with defects planted
on disjoint rows by a seeded generator, so every finding below is exact.

```bash
export PYTHONPATH=src                         # from the repository root (PowerShell: $env:PYTHONPATH="src")
python examples/iot/generate.py examples/iot/data
cd examples/iot
python -m dataforge run dataforge.json --now 2026-10-17T09:00:00
python -m dataforge history dataforge.json
```

| Planted (seed 5) | Reported as |
|---|---|
| 3 devices that stopped reporting 48-58 h ago | pipeline_reliability: `3/22 device_id groups stale` (per-group freshness) |
| 4 temperature spikes (95-140 C) | validity: `temperature` above max |
| 6 missing humidity readings | completeness: `humidity` (this example tolerates none) |
| 3 repeated (device_id, ts) readings | uniqueness: `device_id+ts` (composite primary key) |
| 2 readings from unregistered devices | validity: `ref:device_id` |
| 3 readings marked `low_battery` with a healthy battery | custom: `rule_1` |

The key feature here is **grouped freshness**: with a dataset-level check this data looks fresh,
because the other 17 devices reported minutes ago. `freshness.group_by` tests every device's newest
record separately, and the 22 groups include the 2 unregistered "ghost" ids.

Try it: append a recent reading for each silent device and rerun. The freshness issue
auto-resolves. `tests/test_example_iot.py` asserts all of this.
