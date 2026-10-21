# Security policy

DataForge runs locally and makes no network calls. Report vulnerabilities by opening a
private security advisory on the repository. Please include a minimal reproducing input.

Hardening in place:
- No `eval`/`exec`: the rule DSL is parsed by a hand-written parser (`checks/dsl.py`).
- Input and output paths are resolved against a base directory and rejected if they escape it.
- SQLite access uses parameterised queries only.
- Notification hooks run only commands written in the project config, as an argv list without a
  shell, with a timeout. Treat the config file as trusted input: anyone who can edit it can run
  commands as the user running DataForge.
- Parsers for config, schemas, pipelines, rules and data files are fuzzed (`tests/test_fuzz.py`);
  malformed input must end in a `DataForgeError`, never an unhandled exception.
