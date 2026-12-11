"""What goes into Qdrant is the fqn the DOMAIN resolved, never the one the caller typed.

Every surface prints the short form — `_short_fqn` strips the project uuid in the Read hook,
in the MCP renderers and in the UI — and since 2026-08-23 the domain accepts it: `qualify_fqn`
canonicalises it before the graph write. The vector routes did not follow. They indexed and
de-indexed on the raw path parameter, so an update by the short form wrote a SECOND Qdrant
point under that spelling while Neo4j kept one node.

Measured the same day, across all four collections: 217 349 points scrolled, **3 corrupted** —
and all three were produced by the three sessions testing the short form, one each, within an
hour. The mechanism is not rare; it is simply new, and it fires on the spelling the product
itself displays.

The create route had always been right (`result["fqn"]`). That asymmetry is what made it
invisible: half the pair does the correct thing.

This gate reads the call sites rather than listing them, because a list of three routes is
written by the person who forgot the fourth.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROUTES = (
    Path(__file__).resolve().parents[3]
    / "services/api-gateway/src/api_gateway/routes/knowledge.py"
)

#: Helpers whose fqn argument reaches Qdrant.
VECTOR_SINKS = {"_index_knowledge_entry", "_remove_knowledge_vectors"}

#: Path parameters that carry whatever the caller typed.
CALLER_SPELLING = {"knowledge_fqn", "fqn", "target_fqn"}


def _canonical_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Local names in ``fn`` that were assigned FROM the domain's answer.

    Origin, not spelling. The first version of this gate flagged any argument literally named
    `fqn`, and two correct call sites use exactly that name for a value read out of
    `result.get("fqn", …)` one line above. A gate that judges by name is superstitious about
    naming, and its failures teach the next reader to rename rather than to fix.
    """
    canonical: set[str] = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Assign):
            continue
        value = node.value
        if isinstance(value, ast.BoolOp):
            value = value.values[0]
        if not (isinstance(value, ast.Call)
                and getattr(value.func, "attr", "") == "get"
                and getattr(getattr(value.func, "value", None), "id", "") == "result"
                and value.args
                and isinstance(value.args[0], ast.Constant)
                and value.args[0].value == "fqn"):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                canonical.add(target.id)
    return canonical


def _offending_args() -> list[str]:
    """Every argument reaching a vector sink that is the caller's spelling, not the domain's."""
    tree = ast.parse(ROUTES.read_text())
    found = 0
    offenders: list[str] = []

    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        canonical = _canonical_names(fn)
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name not in VECTOR_SINKS:
                continue
            found += 1
            args: list[ast.expr] = []
            for arg in node.args:
                args.extend(arg.elts if isinstance(arg, ast.List) else [arg])
            for arg in args:
                # `result.get("fqn") or knowledge_fqn` — the fallback only fires when the
                # domain returned nothing, which is the error path.
                if isinstance(arg, ast.BoolOp):
                    continue
                if not isinstance(arg, ast.Name) or arg.id not in CALLER_SPELLING:
                    continue
                if arg.id in canonical:
                    continue
                offenders.append(f"{name}(… {arg.id} …) at line {arg.lineno}")

    assert found >= 4, f"the vector call sites moved or were renamed: {found}"
    return offenders


def test_the_gate_finds_the_call_sites_at_all() -> None:
    """A discovery that silently finds nothing reads exactly like a clean result."""
    _offending_args()


def test_no_vector_write_uses_the_spelling_the_caller_typed() -> None:
    """The whole defect, as a property of every call site.

    A raw path parameter reaching Qdrant means the same entry can exist twice in search and
    once in the graph — or, on delete, that the real point survives a deletion the caller was
    told succeeded.
    """
    offenders = _offending_args()

    assert not offenders, (
        "these send the caller's spelling to the vector store, which duplicates the entry "
        f"there while the graph keeps one node: {offenders}"
    )
