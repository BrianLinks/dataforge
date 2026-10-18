# ADR 0004: Standard-library-only core with unittest-compatible tests

**Status:** accepted

**Context.** The tool targets local use with no paid services; installation friction should be
minimal, and the test suite should run anywhere Python runs.

**Decision.** No runtime dependencies. Configuration and schema validation are hand-written
and report precise paths (`config.datasets[0].freshness`). Tests subclass `unittest.TestCase`
so they run under both `unittest` and `pytest`. Hypothesis-based tests are optional.

**Consequences.** More validation code than a pydantic model would need, in exchange for no
install step and complete control over error messages.
