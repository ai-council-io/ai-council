"""A logging call's placeholders and its arguments must agree (found live, 2026-09-18).

## Why this is a gate and not a review note

`logging` catches the formatting error itself. The process does not crash, the caller does not
notice, and the line the author wrote is REPLACED in the log by:

    --- Logging error ---
    TypeError: not all arguments converted during string formatting
    Message: 'Branch sync for project %s: repos=%d … inactive=%d'

So the defect is invisible to every instrument this project runs — ruff, pyright and 22 000
unit tests were all green over it — and its cost is paid by whoever is reading logs at 2am and
finds the summary line missing. Measured: `orchestrator_service.servicer` had carried two extra
arguments since the sweep gained `branches_pending`/`converged`, and the pass summary had not
printed once since.

## What the walk does and does not see

It reads every `logger.<level>(...)` call whose format string is a LITERAL (including implicit
concatenation, which is how long lines are written here) and compares `%`-placeholders against
positional arguments. `%%` is not a placeholder and is removed first.

Skipped deliberately, each because the answer cannot be read statically: a format built with
`%`, `+` or `.format`, and a call using `*args`. `exc_info=`/`extra=` are keyword arguments and
were never counted. A skipped call is not a pass — it is outside what this instrument can say,
and the population floor below is what keeps a broken walk from reading as a clean tree.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
_ROOTS = ("services", "packages")
_LEVELS = frozenset({"debug", "info", "warning", "error", "exception", "critical"})
#: The `%`-conversions Python's logging actually applies, including width/precision and the
#: mapping form `%(name)s`. Deliberately not `%.` — a bare `%` followed by a letter that is not
#: a conversion is a literal percent, and counting it would fail correct code.
_PLACEHOLDER = re.compile(
    r"%(?:\(\w+\))?[-+ #0]*[\d*]*(?:\.[\d*]+)?[hlL]?[diouxXeEfFgGcrsa]",
)
#: Measured 2026-09-18: 1 915 calls satisfy the conditions above. A floor rather than the exact
#: number — the tree grows — and it exists because a walk that finds nothing and a tree with no
#: defects produce the same green.
_MIN_POPULATION = 1500


def _literal_format(node: ast.expr) -> str | None:
    """The format string when it is a literal, else ``None`` (the skip, stated in the doc)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _logging_calls() -> list[tuple[Path, int, str, int]]:
    out: list[tuple[Path, int, str, int]] = []
    for root in _ROOTS:
        for path in sorted((REPO / root).rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if "proto-gen" in str(path):
                continue  # generated
            try:
                tree = ast.parse(text)
            except SyntaxError:  # pragma: no cover — a file that does not parse is louder
                continue
            for node in ast.walk(tree):
                if (
                    not isinstance(node, ast.Call)
                    or not isinstance(node.func, ast.Attribute)
                    or node.func.attr not in _LEVELS
                    or not node.args
                    or any(isinstance(a, ast.Starred) for a in node.args)
                ):
                    continue
                fmt = _literal_format(node.args[0])
                if fmt is None:
                    continue
                out.append((path, node.lineno, fmt, len(node.args) - 1))
    return out


def test_every_literal_log_line_has_one_argument_per_placeholder() -> None:
    calls = _logging_calls()
    assert len(calls) >= _MIN_POPULATION, (
        f"the walk found only {len(calls)} literal-format logging calls — it is broken, and a "
        f"broken walk over a clean tree is indistinguishable from a clean walk"
    )

    mismatched = [
        (str(path.relative_to(REPO)), line, len(_PLACEHOLDER.findall(fmt.replace("%%", ""))), given)
        for path, line, fmt, given in calls
        if len(_PLACEHOLDER.findall(fmt.replace("%%", ""))) != given
    ]

    assert not mismatched, (
        "these logging calls would raise inside `logging` and print nothing but an error — "
        "the line the author wrote never reaches the log, and no test or type checker can see "
        "it: " + "; ".join(
            f"{path}:{line} ({holes} placeholders, {given} arguments)"
            for path, line, holes, given in mismatched
        )
    )
