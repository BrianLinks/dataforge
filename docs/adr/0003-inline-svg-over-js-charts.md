# ADR 0003: Server-side inline SVG instead of a JavaScript chart library

**Status:** accepted

**Context.** The dashboard should open offline from a file, contain no third-party code, and
render identically for identical data.

**Decision.** Generate SVG strings in Python with fixed number formatting; emit no scripts and
reference no external assets.

**Consequences.** Output is deterministic and diffable, and tests assert there is no `<script>`
tag or external URL. We forgo interactivity beyond native SVG `<title>` tooltips.
