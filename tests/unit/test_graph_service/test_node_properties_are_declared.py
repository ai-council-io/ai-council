"""Every property the domain writes has an export verdict, or the build fails.

This is the gate that makes AF-28 unrepeatable. The defect was not a wrong line
of code — it was that a property could be added to a `:Convention` or a
`:KnowledgeEntry` and nobody had to decide whether it should survive a copy to
another project. Twelve of them accumulated that way, including
``provisional_until``, whose absence promotes a machine draft to verified truth,
and the deletion stamps, whose absence lets a policy re-sync revive a rule a
human removed on purpose.

Where the expectations come from
--------------------------------

Not from the registry. An author who forgets to declare a property forgets to
list it here too, so a test built from the registry would pass exactly when it
matters least. The list of properties is taken from **what the write path
actually writes**:

* the keys ``_build_convention_props`` / ``_build_knowledge_props`` return — the
  functions are called, not read;
* the assignment targets inside the Cypher constants the domain executes, found
  by first asking each query which variable it binds the label to.

The second source over-approximates a little: ``WHERE k.deleted_at = $x`` looks
like an assignment. That is the safe direction — a false positive costs one
verdict in the registry, a false negative costs a silently laundered property.

The integration counterpart (``tests/integration/…_roundtrip``) asks Neo4j itself
what ended up on the node, which catches anything this static pass cannot see.
"""

from __future__ import annotations

import importlib
import inspect
import pathlib
import re

import pytest
from ai_council_shared.export import NODE_FIELDS, declared_properties
from graph_service import domain as domain_pkg
from graph_service.domain.conventions import (
    _build_convention_props,
    _seed_props,
)
from graph_service.domain.knowledge.node_props import _build_knowledge_props

#: The IMPORTED `domain` package — the knowledge domain is a subpackage of it (RF-2.6).
DOMAIN = pathlib.Path(inspect.getfile(domain_pkg)).resolve().parent

#: `KnowledgeRevision` (ADR-233, BR-D4) travels inside its entry's `revisions` (format 1.4), so its properties need
#: verdicts too; it has no property builder — every property it holds is written by Cypher.
LABELS = ("Convention", "KnowledgeEntry", "KnowledgeRevision")

#: Which variable a query binds the label to, e.g. ``(c:Convention`` → ``c``.
_LABEL_BINDING = r"\((\w+)\s*:\s*{label}\b"

#: An assignment to that variable's property. Cypher writes them as
#: ``SET x.p = v`` (comma-separated for several), and ``REMOVE x.p`` for a drop.
_ASSIGNMENT = r"\b{var}\.(\w+)\s*="
_REMOVAL = r"\bREMOVE\b([^\n]*)"
#: A projection. ``AS`` appears only in RETURN/WITH, so this finds the properties
#: the domain READS — and reading one is the stronger signal of the two: the
#: product depends on it, and depending on a property without deciding whether it
#: survives a copy is exactly the defect.
_PROJECTION = r"\b{var}\.(\w+)\s+AS\b"


def _module_name(path: pathlib.Path) -> str:
    """The dotted name of a module under `domain`, a package's `__init__.py` named by its package."""
    parts = path.relative_to(DOMAIN).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(("graph_service.domain", *parts))


def _scannable(module_name: str, source: str) -> str:
    """The module's Cypher as text, from both directions the domain writes it.

    **Substituted source.** ``f"SET k.{PROMOTED_AT} = $x"`` names a property as
    surely as a literal does, and a scan that only reads literals is blind to it —
    which is how the promotion stamps stayed invisible until this substitution was
    added. The values come from the imported module's namespace, so there is no
    list to keep in step.

    **The evaluated constants.** Substitution reaches a name the source spells out
    and nothing else, so a query ASSEMBLED at import time is invisible to it:
    ``", ".join(f"k.{p} = ${p}" for p in FRESHNESS_STAMP_PROPERTIES)`` (the retired
    stamp's writer; its removal at start is assembled the same way) leaves no
    property name anywhere in the source. That construction is not exotic — it is
    the shape this repository prefers, because a query built from one tuple cannot
    drift from the projection built beside it — and it hid all five freshness
    properties from this gate from the day they were written. They surfaced only
    when an unrelated change happened to project ONE of them by hand (2026-09-08).
    So the module's evaluated string constants are scanned too: however a query is
    assembled, by the time it can be executed it is a string that names its own
    properties.
    """
    module = importlib.import_module(module_name)
    constants: list[str] = []
    for name, value in vars(module).items():
        if name.isupper() and isinstance(value, str) and value:
            constants.append(value)
            source = source.replace("{" + name + "}", value)
    return source + "\n" + "\n".join(constants)


def _named_by_cypher(label: str) -> set[str]:
    """Properties the domain's Cypher writes, drops or reads for this label."""
    found: set[str] = set()
    # Recursive, `__init__.py` included: a package's root module is its `__init__.py`.
    for path in sorted(DOMAIN.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if f":{label}" not in source:
            continue
        source = _scannable(_module_name(path), source)
        for var in set(re.findall(_LABEL_BINDING.format(label=label), source)):
            found.update(re.findall(_ASSIGNMENT.format(var=var), source))
            found.update(re.findall(_PROJECTION.format(var=var), source))
            for clause in re.findall(_REMOVAL, source):
                found.update(re.findall(rf"\b{var}\.(\w+)", clause))
    return found


def _written_by_builders(label: str) -> set[str]:
    """Keys the property builders actually return — the functions are called."""
    if label == "Convention":
        props = _build_convention_props(
            "n", "d", "must", "architecture", {"operator": "OR", "conditions": []},
            "entity", "pid",
            author_ids=["u"], is_draft=True, draft_owner_id="u", enabled=False,
        )
        # The policy seed writes two more of its own.
        seeded = _seed_props("pid", _first_default())
        return set(props) | set(seeded)
    if label == "KnowledgeRevision":
        return set()
    props = _build_knowledge_props(
        "note", "t", "c", "markdown", ["tag"], ["pat"], "pid",
        "2026-01-01T00:00:00Z",
        author_ids=["u"], is_draft=True, draft_owner_id="u",
        cited_files=["a.py"], work_ref="mr/1", applies_when="always",
    )
    return set(props)


def _first_default() -> object:
    from ai_council_shared.default_conventions import (  # noqa: PLC0415
        load_default_conventions,
    )
    return load_default_conventions()[0]


@pytest.mark.parametrize("label", LABELS)
def test_every_written_property_has_an_export_verdict(label: str) -> None:
    written = _written_by_builders(label) | _named_by_cypher(label)
    undeclared = sorted(written - declared_properties(NODE_FIELDS[label]))
    assert not undeclared, (
        f"{label}: these properties are written by the domain and have no verdict "
        f"in the export field registry: {undeclared}. Add a NodeField for each — "
        f"CARRIED if a copy of the entry should keep it, RECOMPUTED if the target "
        f"derives it, SOURCE_LOCAL if it means nothing elsewhere. Leaving one out "
        f"is how a deleted convention arrives merely disabled and a provisional "
        f"entry arrives as verified truth."
    )


@pytest.mark.parametrize("label", LABELS)
def test_the_gate_actually_sees_the_write_path(label: str) -> None:
    """A gate that found nothing would pass forever. Pin that it found the writes.

    Named properties rather than a count: a count drifts and gets bumped, while a
    property that stopped being visible to the scan is a real hole.
    """
    written = _written_by_builders(label) | _named_by_cypher(label)
    expected = {
        "Convention": {
            "name", "description", "severity", "enabled", "content_hash",
            "deleted_at", "deleted_by", "retired_by", "superseded_by_fqn",
            "seeded_default",
        },
        "KnowledgeEntry": {
            "title", "content", "content_hash", "validation_state",
            "provisional_until", "archived_at", "archived_by",
            "provenance_source", "applies_when",
            # Interpolated as ``k.{PROMOTED_AT}``: proof the constant
            # substitution above is still happening.
            "promoted_at", "promoted_from_hash",
        },
        "KnowledgeRevision": {
            "entry_fqn", "revision", "content", "based_on", "tombstone", "merged_into",
            # Assembled at import time from `READING_PROPERTIES` / `CITATION_PROPERTIES`: proof the evaluated
            # constants are still scanned.
            "uncommitted_state", "provenance_files",
        },
    }[label]
    assert expected <= written, (
        f"{label}: the write-path scan no longer sees "
        f"{sorted(expected - written)} — it is looking in the wrong place, so "
        f"the verdict check above has stopped guarding anything"
    )
