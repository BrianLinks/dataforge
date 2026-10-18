# ADR 0002: A small expression language instead of Python callbacks

**Status:** accepted

**Context.** Cross-field rules must live in versioned config files that non-programmers can
edit and that are safe to run on untrusted configuration.

**Decision.** Parse a restricted expression language with a hand-written parser; never call
`eval`. Rules compile once and evaluate against typed rows with null-aware semantics.

**Consequences.** Rules are data, can be fingerprinted into the run id, and cannot execute
arbitrary code. Expressiveness is limited to the built-in function set; adding a function
means adding it to `FUNCTIONS` with an arity range.
