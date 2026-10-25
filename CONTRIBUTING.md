# Contributing

## Setup

```bash
git clone <repo> && cd dataforge
pip install -e ".[dev]"      # pytest, hypothesis, ruff, mypy, coverage
make test                    # stdlib unittest; no installs needed
```

## Windows

`make` is not installed by default. Use the scripts directly (PowerShell):

```powershell
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
python scripts\release_check.py --strict      # same as `make check-strict`
```

PowerShell 5.1 has no `&&`; run commands on separate lines or separate them with `;`.

## Before sending a change

```bash
ruff check src tests
mypy src
coverage run -m pytest && coverage report --fail-under=85
```

`python scripts/release_check.py` (or `make check`) runs all of this, writes `release_check_report.txt` with the
complete output of anything that did not pass, plus version consistency, a packaging install test, a CLI smoke
test and a docs-link check in one go. Skipped tools are listed explicitly; before a release use
`make check-strict`, which fails if anything could not run. CI runs the same commands on
Python 3.12-3.14.

## Conventions

- Standard library only at runtime. A new runtime dependency needs an ADR in `docs/adr/`.
- Tests subclass `unittest.TestCase` so they run under both `unittest` and `pytest`. Use
  `tests/props.py` (`forall`) for seeded property tests; put shrinking-dependent properties in
  `tests/test_hypothesis.py`.
- Every user-facing error is a `DataForgeError` subclass with a message that says what to fix and
  where (config path, row number, column).
- Anything written to disk goes through `fsutil.atomic_write_text` or the pipeline's
  partial-file-then-rename flow.
- Reports and exports must be deterministic: no wall-clock reads inside rendering; pass the time in.
- Performance claims need a number from `benchmarks/` with the date and caveats in
  `docs/BENCHMARKS.md`. Never report a figure taken under `tracemalloc` as throughput.

## Fuzzing

`tests/test_fuzz.py` feeds mutated configs, schemas, pipelines, rules and hostile data files to
every parser and through the engine; the only acceptable outcomes are success or a clean
`DataForgeError`. It runs a small campaign by default. For a longer one:

```bash
FUZZ_SEED_OFFSET=100 FUZZ_SCALE=4 make test     # different seeds, 4x iterations
```

When it finds a crash, fix the cause at its source, add a targeted regression test, and keep the
fuzz test as is.

## Differential tests

`tests/test_differential.py` checks the real checks against short, independently written reference
implementations (plain loops and `Counter`s) on thousands of random datasets with nulls, junk and
boundary values, and compares CSV-on-disk runs with tiny chunk sizes against feeding the same rows
directly. When you change a check's semantics, update the reference deliberately; a mismatch means
either a bug or an undocumented behaviour change. It honours `FUZZ_SEED_OFFSET` and `FUZZ_SCALE`.

## Commits

Small, real steps with conventional prefixes (`feat`, `fix`, `perf`, `test`, `docs`, `refactor`,
`chore`). Do not squash history.

## Adding a check family

1. Implement `observe(RowContext)` and `results() -> list[MetricResult]` in `src/dataforge/checks/`.
2. Set `covers` on each metric so the coverage score counts it.
3. Wire it into `engine.build_checks`, add config parsing if it needs options.
4. Test the check directly and through `run_dataset`.
