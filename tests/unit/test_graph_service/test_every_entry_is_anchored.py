"""Lint-style guard: every function that creates a knowledge entry anchors it.

ADR-061 B2.5. Once reads narrow to branches, an entry with no ``ANCHORED_IN``
edge answers nobody — and it fails silently, because the entry exists, the write
reported success, and only the reader notices something missing.

This already happened once: ``import_knowledge`` writes its node with a raw
MERGE rather than through ``create_knowledge``, so imported bundles arrived
unanchored and were rescued only by the next sweep's migration. The migration is
a safety net, not a design; a write path added later would re-open the hole and
nothing would say so.

Checked per FUNCTION rather than per module on purpose: ``knowledge.py`` both
creates and anchors, so a module-level check passes the moment one function in
it anchors — including for a new sibling that does not.
"""

from __future__ import annotations

import ast
import inspect
import pathlib

from graph_service import domain as domain_pkg

#: The IMPORTED domain package, so a copy of it first on PYTHONPATH is what the guard reads.
DOMAIN = pathlib.Path(inspect.getsourcefile(domain_pkg) or "").parent

#: Source fragments that create a ``KnowledgeEntry`` node — through the node
#: helper, or a raw Cypher MERGE naming the label.
_CREATE_MARKERS = (
    'upsert_node("KnowledgeEntry"',
    "upsert_node('KnowledgeEntry'",
    '_IMPORT_NODE_CYPHER.format(label="KnowledgeEntry")',
)

#: Anchoring it — the two entry points into the anchor machinery.
_ANCHOR_MARKERS = ("_anchor_new_entry(", "anchor_entry(")


def _module_functions(source: str) -> dict[str, str]:
    """``{name: source}`` for every function defined in a module."""
    tree = ast.parse(source)
    return {
        node.name: (ast.get_source_segment(source, node) or "")
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _anchors(name: str, bodies: dict[str, str], seen: set[str]) -> bool:
    """Does this function anchor, directly or through a same-module helper?

    One level of delegation is not a loophole, it is how the import path is
    written: it decides between replaying the bundle's own anchors and falling
    back to the project's defaults, and that decision is a helper. Following the
    call graph keeps the gate honest without a list of blessed helper names —
    which is the shape that let ``kb-marker.sh`` become invisible to the hook
    gate, and the same mistake here would be a list nobody updates.
    """
    if name in seen:
        return False
    seen.add(name)
    body = bodies.get(name, "")
    if any(marker in body for marker in _ANCHOR_MARKERS):
        return True
    return any(
        f"{callee}(" in body and _anchors(callee, bodies, seen)
        for callee in bodies
        if callee != name
    )


def _anchored_by_its_callers(name: str, bodies: dict[str, str]) -> bool:
    """A creator that only writes (``_write_imported_entry``, KR-29) is answered for by whoever calls it:
    every caller in its module anchors, and it has at least one. A caller that does not is the offence."""
    callers = [other for other, body in bodies.items() if other != name and f"{name}(" in body]
    return bool(callers) and all(_anchors(caller, bodies, set()) for caller in callers)


def _functions_creating_entries() -> list[tuple[str, str, bool]]:
    """``(module, function, anchors)`` for every function that creates an entry."""
    found: list[tuple[str, str, bool]] = []
    # Recursive, `__init__.py` included: the knowledge domain is a package of modules (RF-2.6),
    # and a package's root module is its `__init__.py`.
    for path in sorted(DOMAIN.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if not any(marker in source for marker in _CREATE_MARKERS):
            continue
        bodies = _module_functions(source)
        for name, body in bodies.items():
            if any(marker in body for marker in _CREATE_MARKERS):
                anchored = _anchors(name, bodies, set()) or _anchored_by_its_callers(name, bodies)
                found.append((path.relative_to(DOMAIN).as_posix(), name, anchored))
    return found


def test_every_function_that_creates_an_entry_also_anchors_it() -> None:
    offenders = [
        f"{module}::{func}"
        for module, func, anchors in _functions_creating_entries()
        if not anchors
    ]

    assert not offenders, (
        "these functions create a KnowledgeEntry without anchoring it to a "
        f"branch: {offenders}. An unanchored entry answers nobody once reads "
        "narrow to branches (ADR-061), and nothing else reports it."
    )


def test_the_gate_can_fail() -> None:
    """A creator whose helper does NOT anchor is still reported.

    Without this the delegation-following above could quietly accept anything:
    a gate that only ever passes says nothing about the code it guards.
    """
    bodies = {
        "creator": 'async def creator():\n    await helper()\n'
                   '    _IMPORT_NODE_CYPHER.format(label="KnowledgeEntry")\n',
        "helper": "async def helper():\n    pass\n",
    }
    assert not _anchors("creator", bodies, set())
    bodies["helper"] = "async def helper():\n    await _anchor_new_entry()\n"
    assert _anchors("creator", bodies, set())


def test_a_writer_is_answered_for_by_every_caller() -> None:
    """Two callers, one of which does not anchor: the entry it writes is unanchored, so the writer is
    reported. No caller at all is reported too: nobody answers for it."""
    writes = 'async def writes():\n    _IMPORT_NODE_CYPHER.format(label="KnowledgeEntry")\n'
    anchors = "async def anchors():\n    await writes()\n    await _anchor_new_entry()\n"
    forgets = "async def forgets():\n    await writes()\n"
    assert _anchored_by_its_callers("writes", {"writes": writes, "anchors": anchors})
    assert not _anchored_by_its_callers("writes", {"writes": writes, "anchors": anchors, "forgets": forgets})
    assert not _anchored_by_its_callers("writes", {"writes": writes})


def test_the_guard_actually_looks_at_something() -> None:
    """A guard that matches nothing passes forever."""
    # Judged in the knowledge modules wherever the two writers live (RF-2.6), not in one file.
    found = {func: module for module, func, _ in _functions_creating_entries()
             if module.startswith("knowledge")}

    assert "create_knowledge" in found
    assert "_write_imported_entry" in found, (
        "the import path no longer matches the create markers — it either moved "
        "or writes entries some other way, and the guard is now blind to it"
    )
    source = (DOMAIN / found["_write_imported_entry"]).read_text(encoding="utf-8")
    assert _anchored_by_its_callers("_write_imported_entry", _module_functions(source)), (
        "import_knowledge writes through _write_imported_entry and places its anchors itself"
    )
