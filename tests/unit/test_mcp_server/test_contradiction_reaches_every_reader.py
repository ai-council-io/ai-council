"""A declared supersession must show up on every surface that hands knowledge to a reader (AF-134).

The judge worked, the verdict was cached, the curation report printed it — and an agent that
received both incompatible entries through `brief_me_on` or the context hook was told nothing
and picked one at random. That is what this file is a gate against, and the defect was never
in the detection: it was five hops downstream, in a projection nobody joined to a renderer.

The judge is gone (KC-2.21); what still travels this seam is the author's declaration that one
entry replaces another, and a declaration always names its stale end. So every row here is
directed, and an undirected one — the judge's open pair — must reach no surface at all.

## Why a sentinel rather than a list of expectations

The seam is long — graph row → row shaper → REST schema → renderer — and every hop carries its
own hand-written list of names. A test asserting "the renderer prints a reason" passes on a
renderer wired to a field the shaper never fills. So a distinctive marker goes into the graph
row and is looked for in the FINAL text of each surface: a hop that drops it fails here
whatever the code looks like. Same method as `test_export_field_registry.py` (AF-28), which
was written after ten hops each dropped something different.

## Every case has a control that must come back different

An entry with no contradictions must print nothing anywhere. Without that half, "renders a
warning" would be satisfied by a renderer that warns about everything — and a warning on
every entry is the same as no warning at all.
"""

from __future__ import annotations

import json
from types import ModuleType
from typing import Any

import pytest
from api_gateway.schemas.enforcement import KnowledgeItemSchema
from api_gateway.schemas.entity_context import EntityKnowledge
from api_gateway.schemas.knowledge import KnowledgeItem
from graph_service.domain.knowledge.rows import read_contradictions
from mcp_server.hook_delivery.file_context import FileContextRequest, render_file_context
from mcp_server.tools.enforcement import _fmt_brief
from mcp_server.tools.knowledge_tool import _format_knowledge_entry, _format_knowledge_list

#: The marker. Distinctive enough that finding it cannot be a coincidence, and it stands in
#: for the declaring author's reason — the part a reader actually acts on.
REASON = "SENTINEL-9f3a the two entries name different owners for base_url"
SIBLING = "proj-uuid::knowledge/decision/the-other-entry"


def _graph_row(**over: Any) -> dict[str, Any]:
    """A row shaped the way the Cypher projection returns it."""
    row: dict[str, Any] = {
        "fqn": "proj-uuid::knowledge/decision/this-entry",
        "type": "decision",
        "title": "This entry",
        "content": "the body",
        "format": "markdown",
        "contradictions": [{
            "fqn": SIBLING,
            "title": "The other entry",
            "reason": REASON,
            "source": "declared",
            "since": "2026-08-12T01:30:00+00:00",
            "direction": "this_is_stale",
            "stale_reason": "",
        }],
    }
    if over:
        row["contradictions"][0].update(over)
    return row


def _shaped(**over: Any) -> dict[str, Any]:
    """The row after graph-service's shaper — what every downstream hop actually receives."""
    row = _graph_row(**over)
    return {**row, "contradictions": read_contradictions(row)}


# ---------------------------------------------------------------------------
# Hop 1 — the shaper
# ---------------------------------------------------------------------------

def test_the_shaper_carries_the_reason_out_of_the_row() -> None:
    (item,) = read_contradictions(_graph_row())
    assert item["reason"] == REASON
    assert item["fqn"] == SIBLING


def test_the_shaper_is_total_over_junk() -> None:
    """Neo4j enforces nothing about property types, so a hostile row must degrade, not raise.

    A link written by an older build must cost its own warning at most — never the listing it
    is part of, which is the class `test_read_path_is_total.py` exists for.
    """
    assert read_contradictions({"contradictions": None}) == []
    assert read_contradictions({"contradictions": ["not a mapping", 7]}) == []
    # A row naming no sibling is dropped: a warning that cannot say WHICH entry disagrees is
    # not actionable, and rendering it would spend a reader's attention on nothing.
    assert read_contradictions({"contradictions": [{"reason": "orphaned"}]}) == []
    # A row with a junk field degrades to an empty field, not to a lost listing.
    (junk,) = read_contradictions({"contradictions": [
        {"fqn": SIBLING, "direction": "sibling_is_stale", "title": 7},
    ]})
    assert junk["title"] == "7"


def test_a_row_that_names_no_stale_end_is_dropped() -> None:
    """A declaration always names its stale end, so a row without one is a stray.

    Delivered, it would ask the reader to settle what the author already settled — the
    judge's "read both" shape, which went with the judge (KC-2.21). An unknown direction is
    dropped for the same reason: trusting it would let a stray value demote the entry that
    was right.
    """
    for direction in ("", "yes", None):
        assert read_contradictions({"contradictions": [
            {"fqn": SIBLING, "reason": REASON, "direction": direction},
        ]}) == [], direction
    # The control: the same row naming a side survives.
    assert read_contradictions({"contradictions": [
        {"fqn": SIBLING, "reason": REASON, "direction": "sibling_is_stale"},
    ]})


# ---------------------------------------------------------------------------
# Hop 2 — the REST schemas, which are FILTERS
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "model", [KnowledgeItemSchema, EntityKnowledge, KnowledgeItem],
    ids=["brief_me_on", "entity_context", "knowledge_listing"],
)
def test_every_response_model_declares_the_field(model: type) -> None:
    """A key graph-service returns and no model declares is dropped, and nobody is told.

    This exact hop has eaten `branches`, `has_more`, the provenance trio and `work_ref` on
    this seam already — each time with every unit test green, because none of them crossed
    the boundary.
    """
    shaped = _shaped()
    payload = {
        "fqn": shaped["fqn"], "type": shaped["type"], "title": shaped["title"],
        "content": shaped["content"], "contradictions": shaped["contradictions"],
    }
    dumped = json.loads(model(**payload).model_dump_json())
    assert dumped["contradictions"], f"{model.__name__} dropped the whole field"
    assert dumped["contradictions"][0]["reason"] == REASON, (
        f"{model.__name__} declared the field but not the reason inside it"
    )


# ---------------------------------------------------------------------------
# Hop 2b — the field-by-field projections between the services
# ---------------------------------------------------------------------------

def test_the_proto_and_both_projections_carry_it() -> None:
    """The hop this gate MISSED on its first pass, which is why it is here now.

    Declaring the field on the response model is not enough: rag-service builds the proto
    message field by field, and the gateway maps it back field by field. Either projection
    drops whatever it does not name, silently. The first version of this file asserted the
    schema and the renderers and would have shipped a field that never crossed either hop.

    Both are now single mappers, so the assertion is structural rather than a search for a
    string: one constructor per service, and it names the field.
    """
    import inspect

    from api_gateway.routes import enforcement as gateway_route
    from rag_service import servicer as rag_servicer

    for module, class_name, mapper in (
        (rag_servicer, "KnowledgeItem", rag_servicer._knowledge_item),  # noqa: SLF001
        (gateway_route, "KnowledgeItemSchema", gateway_route._knowledge_item),  # noqa: SLF001
    ):
        built = _construction_sites(module, class_name)
        assert built == 1, (
            f"{module.__name__} builds {class_name} in {built} places; a field added to "
            "it will reach some callers and not others"
        )
        assert "contradictions=" in inspect.getsource(mapper)


def _construction_sites(module: ModuleType, class_name: str) -> int:
    """How many places in *module* construct *class_name*, read from the AST.

    This was `src.count("KnowledgeItem(") == 1` until a peer executed the predicate that
    judges such checks — "can the property be broken without changing the number?" — and
    found four ways it could (audit AF-172):

        KnowledgeItem (…)                  a space before the bracket
        import KnowledgeItem as KI; KI(…)  an alias
        cls = KnowledgeItem; cls(…)        through a variable
        KnowledgeItem.model_construct(…)   pydantic's other constructor

    Two of the four are ordinary — an import alias, and `model_construct`, which is what
    somebody adding a fast path without validation reaches for. So the check held on a
    convention that everyone spells it the same way, and that convention was written
    nowhere.

    Counting `ast.Call` nodes is free of all four by construction: an alias binds a NAME,
    and both the direct call and `model_construct` resolve through it.
    """
    import ast  # noqa: PLC0415
    import inspect  # noqa: PLC0415

    tree = ast.parse(inspect.getsource(module))
    # Names that refer to the class here: the class itself and any import alias for it.
    names = {class_name}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(a.asname or a.name for a in node.names if a.name == class_name)
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Name) \
                and node.value.id in names:
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))

    sites = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in names:
            sites += 1
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) \
                and func.value.id in names:
            # `KnowledgeItem.model_construct(...)` builds one just as surely.
            sites += 1
    return sites


# ---------------------------------------------------------------------------
# Hop 3 — the renderers an agent actually reads
# ---------------------------------------------------------------------------

def _brief(entry: dict[str, Any]) -> str:
    return _fmt_brief({"target_fqn": "f", "target_type": "t", "knowledge": [entry]})


def _single(entry: dict[str, Any]) -> str:
    return _format_knowledge_entry(entry["fqn"], entry)


def _listing(entry: dict[str, Any]) -> str:
    return _format_knowledge_list(
        {"entries": [{**entry, "tags": [], "linked_count": 0}], "total": 1},
        offset=0,
    )


def _hook(entry: dict[str, Any]) -> str:
    """What the context hook actually PRINTS: mcp-server's whole render (HK-1.2), not one of its
    formatters. Written the other way first, it called `_contradiction_lines` directly, and a mutation
    that deleted the line WIRING that formatter into the output left it green. A renderer nothing calls
    renders nothing. This is also the LARGEST delivery channel in normal work — it fires on every Read
    and every edit."""
    return render_file_context({"knowledge": [entry]}, FileContextRequest()).text


_SURFACES = {
    "brief_me_on": _brief,
    "get_knowledge": _single,
    "list_knowledge": _listing,
    "context_hook": _hook,
}


@pytest.mark.parametrize("surface", sorted(_SURFACES))
def test_the_warning_reaches_the_surface(surface: str) -> None:
    out = _SURFACES[surface](_shaped())
    assert "superseded" in out.lower(), (
        f"{surface} delivered a knowledge entry another entry was declared to replace, with "
        "no sign of it — the agent picks one of the two at random, which is what happened "
        "before AF-134"
    )


@pytest.mark.parametrize("surface", ["brief_me_on", "get_knowledge", "context_hook"])
def test_the_reason_itself_reaches_the_surface(surface: str) -> None:
    """A flag with no reason costs a reader two re-reads and settles nothing.

    Exempt: `list_knowledge` is a scan, and carries a badge — the reason travels with the
    surfaces that hand over a body.
    """
    assert REASON in _SURFACES[surface](_shaped())


@pytest.mark.parametrize("surface", sorted(_SURFACES))
def test_a_clean_entry_says_nothing(surface: str) -> None:
    """The control. Without it, a renderer that warns about everything would pass above."""
    clean = {**_shaped(), "contradictions": []}
    out = _SURFACES[surface](clean)
    assert "contradict" not in out.lower()
    assert "supersed" not in out.lower()
    assert REASON not in out


# ---------------------------------------------------------------------------
# What the reader is told to DO — the two shapes
# ---------------------------------------------------------------------------

def test_a_directed_pair_tells_the_reader_which_side_to_trust() -> None:
    """AF-135: when the stale side is known, nobody has to decide anything."""
    out = _brief(_shaped(direction="this_is_stale", stale_reason="the other carries ADR-062"))
    assert "SUPERSEDED ON THIS POINT" in out
    assert "ADR-062" in out


def test_the_corrected_side_is_told_it_is_the_current_one() -> None:
    out = _brief(_shaped(direction="sibling_is_stale"))
    assert "older claim" in out


@pytest.mark.parametrize("surface", sorted(_SURFACES))
def test_the_replacement_is_never_told_it_is_contradicted(surface: str) -> None:
    """Both ends carry the edge; the end that REPLACED the other must not read as disputed.

    The listing badge and the card used to paint every row that was not `this_is_stale` as
    CONTRADICTED — a shape for the judge's open pairs, which with the judge gone named exactly
    one entry: the one the author chose over the old one.
    """
    out = _SURFACES[surface](_shaped(direction="sibling_is_stale"))
    assert "CONTRADICTED" not in out
    assert "SUPERSEDED ON" not in out.upper()
    assert "older claim" in out or "SUPERSEDES ANOTHER" in out


@pytest.mark.parametrize("surface", ["brief_me_on", "get_knowledge", "context_hook"])
def test_a_stray_row_past_the_shaper_is_not_worded(surface: str) -> None:
    """The renderers do not trust the shaper to have dropped it.

    A row with no stale end reaching a renderer — a payload from an older build, a fixture —
    is skipped rather than worded as the judge's "read both", which nothing produces now.
    """
    stray = {**_shaped(), "contradictions": [
        {**_graph_row()["contradictions"][0], "direction": ""},
    ]}
    out = _SURFACES[surface](stray)
    assert REASON not in out
    assert "Neither entry is marked newer" not in out
    assert "read both" not in out
