# scripts/internal — called, not run

Machinery invoked by an entry point in `scripts/`. Nothing here is meant to be
run by a person directly.

The rule exists because of a real confusion: `e2e-smoke.sh` used to sit beside
`run-tests.sh`, so "which of these two do I call?" was a fair question with a
wrong answer available. Only one of them is the gate — the wrapper also runs the
Prometheus alert-rule tests, and calling the inner script skips them.

**If you are looking for what to run:**

| Want | Command |
|---|---|
| Unit / integration / contract tests | `bash scripts/run-tests.sh {unit\|integration\|contract\|all}` |
| The gate against a live stack | `bash scripts/run-tests.sh e2e` — no arguments; it carries its own fixture |

**If you are adding a helper:** put it here when it is called by something else,
and keep the top level of `scripts/` for things a person types. Give it a header
that names its entry point, so opening the file answers "how is this reached?"
without a grep.
