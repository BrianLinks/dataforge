# Security policy

DataForge runs locally and makes no network calls. Report vulnerabilities by opening a
private security advisory on the repository. Please include a minimal reproducing input.

Hardening in place:
- No `eval`/`exec`: the rule DSL is parsed by a hand-written parser (`checks/dsl.py`).
- Input and output paths are resolved against a base directory and rejected if they escape it.
- SQLite access uses parameterised queries only.
