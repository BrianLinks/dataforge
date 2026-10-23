# Web logs: onboarding walkthrough

Start from a data file with **no schema**, let DataForge draft one, then watch it catch a bad day.
`generate.py` writes two days of access logs: day 1 is healthy; day 2 has a latency regression, a burst
of 5xx errors and a new `region` column.

```bash
export PYTHONPATH=src                         # from the repository root (PowerShell: $env:PYTHONPATH="src")
python examples/weblogs/generate.py /tmp/wl/data
cd /tmp/wl

python -m dataforge profile data/access_day1.csv                      # 1. look at the data
python -m dataforge infer-schema data/access_day1.csv --name access --out access.json   # 2. draft a schema
```

Create `dataforge.json` next to it (the live file is the one you swap each day):

```json
{"datasets": [{
  "name": "access", "path": "data/access.csv", "schema": "access.json",
  "freshness": {"column": "ts", "max_age_hours": 24},
  "distribution": {"columns": ["latency_ms", "status", "bytes", "method"]}
}]}
```

```bash
cp data/access_day1.csv data/access.csv
python -m dataforge run dataforge.json --now 2026-10-17T06:00:00      # 3. day 1: healthy, baselines saved
cp data/access_day2.csv data/access.csv
python -m dataforge run dataforge.json --now 2026-10-18T06:00:00      # 4. day 2: three findings
python -m dataforge compare data/access_day1.csv data/access_day2.csv --key request_id
```

Day 2 reports three problems and nothing else (no false alarms on `method`, `bytes` or freshness):

| Finding | Why it is caught |
|---|---|
| `latency_ms` drift | PSI against the day-1 baseline (the mean roughly doubled) |
| `status` drift | the 5xx share went from ~1% to ~18%; integer columns with at most 20 distinct values are treated as categories, which is what makes this visible (plain numeric PSI scored it 0.17, under the 0.2 alert) |
| `schema`: unexpected `['region']` | the source has a column the schema does not declare |

`tests/test_example_weblogs.py` runs this exact flow.
