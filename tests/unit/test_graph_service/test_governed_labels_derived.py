"""`GOVERNED_LABELS` is produced by the guards, not copied next to them (ADR-078).

`ai_council_shared.graph_labels.GOVERNED_LABELS` is what two mechanisms read to
decide who may query a label directly: the static gate that refuses such Cypher
outside graph-service (`tests/unit/test_architecture/test_graph_boundary.py`)
and the `Query` RPC's runtime refusal. A hand-kept list would put both of them
one forgotten edit behind the domain — and the whole point of the rule is that
nobody has to remember it.

So the set is derived from the opposite side of the seam. The authority is
graph-service's own read predicates: an alias carrying `is_draft`,
`provisional_until`, `deleted_at`, `archived_at`, `closed_at` or `tombstone` (or handed to
`draft_visibility_filter`) is an alias whose label is only readable through the
domain. Resolve the alias to the label it is bound to and you have the set that
the guards actually define. Add a predicate to a new label and this test fails
until the registry catches up; the author of that predicate never has to know
this file exists.

## Why aliases are resolved per MODULE, not per statement

The predicates do not live in the same string as the pattern that binds the
alias. `GET_KNOWLEDGE_CYPHER` is an f-string that interpolates `_DRAFT_FILTER`,
which is itself a call built at import time — so a statement-scoped scan sees
`WHERE ` and nothing else. Within one domain module an alias is stable (`k` is
the knowledge entry everywhere in `knowledge.py`, `c` the convention in
`conventions.py`), and that is the unit the guards are actually written in.

## The control case

A scanner that finds nothing passes vacuously, so the derivation is exercised
against a synthetic module whose guard names a label that is deliberately NOT in
the registry. If that does not come back, the scan is not looking.
"""

from __future__ import annotations

import ast
import pathlib
import re

import graph_service
import pytest
from ai_council_shared.graph_labels import GOVERNED_LABELS

GRAPH_SERVICE = pathlib.Path(graph_service.__file__).resolve().parent

#: Properties a read predicate tests that the returned row cannot answer for
#: itself — ownership, expiry, lifecycle. `closed_at` is the retired-signal
#: stamp on `:CONTRADICTS`; it is included because the same query shape carries
#: it, and a label that only ever appears behind it is still domain-only.
_GUARDED_PROPS = re.compile(
    r"\b(\w+)\.(is_draft|provisional_until|deleted_at|archived_at|closed_at|tombstone)\b",
)

#: Helpers that BUILD a predicate for an alias instead of spelling it out. The
#: alias is their first argument, and without this the label whose filter is
#: most carefully centralised would be the one the scan misses.
_FILTER_BUILDERS = frozenset({"draft_visibility_filter"})


def _string_leaves(tree: ast.AST) -> str:
    """Every string constant in the module, joined.

    Crude on purpose: f-strings, implicit concatenation and `+` chains all
    reduce to their literal parts, which is exactly what a Cypher scan needs.
    Interpolated names drop out — that is what `_FILTER_BUILDERS` covers.
    """
    return "\n".join(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    )


def _guarded_labels(source: str) -> set[str]:
    """Labels whose alias carries a read predicate somewhere in this module."""
    tree = ast.parse(source)
    text = _string_leaves(tree)

    aliases = {match.group(1) for match in _GUARDED_PROPS.finditer(text)}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _FILTER_BUILDERS
        ):
            aliases.update(
                arg.value
                for arg in node.args
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
            )

    labels: set[str] = set()
    for alias in aliases:
        labels.update(
            re.findall(rf"\(\s*{re.escape(alias)}\s*:([A-Z][A-Za-z0-9_]*)", text),
        )
    return labels


def _modules() -> list[pathlib.Path]:
    return sorted(
        p for p in GRAPH_SERVICE.rglob("*.py") if "__pycache__" not in p.parts
    )


def test_every_guarded_label_is_registered() -> None:
    """A label the domain guards must be a label the boundary protects."""
    guarded: dict[str, list[str]] = {}
    for path in _modules():
        for label in _guarded_labels(path.read_text(encoding="utf-8")):
            guarded.setdefault(label, []).append(path.name)

    assert guarded, (
        "the scan found no guarded label at all — graph-service does not stop "
        "applying read predicates, so this means the scan stopped working"
    )

    missing = {
        label: sorted(mods) for label, mods in guarded.items()
        if label not in GOVERNED_LABELS
    }
    assert not missing, (
        "these labels carry a read predicate in graph-service but are not in "
        f"GOVERNED_LABELS: {missing}. A query outside graph-service may still "
        "read them, and it will get an answer that is wrong rather than small. "
        "Add them to ai_council_shared.graph_labels.GOVERNED_LABELS."
    )


def test_registry_claims_nothing_the_guards_do_not() -> None:
    """The reverse direction: a registered label must have a guard behind it.

    Not symmetry for its own sake. Every entry here costs a caller a domain RPC,
    so a label that lost its predicate — or never had one — has to lose its
    place, or the rule becomes a habit people work around.
    """
    guarded: set[str] = set()
    for path in _modules():
        guarded.update(_guarded_labels(path.read_text(encoding="utf-8")))

    unbacked = sorted(GOVERNED_LABELS - guarded)
    assert not unbacked, (
        f"GOVERNED_LABELS names {unbacked}, but no read predicate in "
        "graph-service applies to them. Either the guard was removed (drop the "
        "label) or it moved somewhere this scan cannot see (fix the scan)."
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            'CYPHER = "MATCH (x:Invoice {pid: $pid}) WHERE x.deleted_at IS NULL RETURN x"',
            "Invoice",
            id="predicate-spelled-out",
        ),
        pytest.param(
            'F = draft_visibility_filter("y")\n'
            'CYPHER = f"MATCH (y:Payslip) WHERE {F} RETURN y"',
            "Payslip",
            id="predicate-built-by-helper",
        ),
    ],
)
def test_scan_finds_a_guard_it_was_not_told_about(source: str, expected: str) -> None:
    """The control case — without it the two tests above pass by finding nothing.

    Both shapes matter: the second is the one a statement-scoped scan misses,
    and it is the shape the real code uses most.
    """
    assert _guarded_labels(source) == {expected}
