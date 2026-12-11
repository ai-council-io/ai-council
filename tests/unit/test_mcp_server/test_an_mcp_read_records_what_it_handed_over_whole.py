"""An MCP read that hands an entry over whole names it in the form telemetry can record.

## What went wrong without this

Telemetry records which entries a tool delivered by harvesting the rendered answer
(`safe_identifiers_from_rendered`), and it keeps only a project-scoped FQN — `<pid>::…` —
because that one check refuses branch names and code paths together (AM-2.2). The two tools
that hand bodies over whole did not print that form:

    get_knowledge   echoed the FQN the CALLER passed, and the hooks print the short form
                    (`knowledge/decision/…`), so 745 of 1 527 successful reads in 14 days
                    (2026-09-14..28, this machine) recorded nothing
    brief_me_on     rendered whole entries with no FQN at all — 870 calls, 0 recorded

So the redelivery filter (ADR-157) could not see what an agent had just read through MCP, and
the access aggregate under-counted every such read.

## What holds now

The FQN the SERVER resolved is printed: `get_knowledge`'s header names the entry found, not
the argument, and each whole `<knowledge>` element in a brief carries its FQN. An entry a
brief only NAMES (`<knowledge_omitted>`) keeps the short form, so it is not recorded as
delivered — its body was not handed over.
"""

from __future__ import annotations

from typing import Any

from ai_council_shared.telemetry.identifiers import safe_identifier, safe_identifiers_from_rendered
from mcp_server.tools.enforcement import _fmt_brief  # noqa: PLC2701
from mcp_server.tools.knowledge_tool import _format_knowledge_entry  # noqa: PLC2701

PID = "a1000000-0000-4000-8000-000000000001"
SHORT = "knowledge/decision/01e21c3a0fab4dde8c66b6d98b5bc0c6"
FULL = f"{PID}::{SHORT}"


def _entry(fqn: str = FULL) -> dict[str, Any]:
    """What `GET /knowledge/{fqn}` returns — its `fqn` is `k.fqn`, pinned below."""
    return {
        "fqn": fqn,
        "type": "decision",
        "format": "markdown",
        "title": "A decision",
        "content": "The body.",
        "content_hash": "h",
        "tags": [],
        "affected_patterns": [],
    }


def test_a_read_by_the_short_form_records_the_entry() -> None:
    """The form the hooks print is the form agents pass — and it recorded nothing."""
    out = _format_knowledge_entry(SHORT, _entry())
    assert safe_identifiers_from_rendered(out) == [safe_identifier(FULL)], out[:300]


def test_a_read_by_the_full_form_records_the_same_identifier() -> None:
    """Control: the form that always recorded still does, and to the same identifier."""
    out = _format_knowledge_entry(FULL, _entry())
    assert safe_identifiers_from_rendered(out) == [safe_identifier(FULL)]


def test_an_answer_without_a_resolved_fqn_names_what_was_asked() -> None:
    """A server that sends no `fqn` is not answered with an empty attribute."""
    entry = _entry()
    del entry["fqn"]
    out = _format_knowledge_entry(SHORT, entry)
    assert f'fqn="{SHORT}"' in out


def _brief(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"target_fqn": f"{PID}::file/ai-council/x.py", "target_type": "File",
            "knowledge": list(entries), "conventions": []}


def test_a_brief_records_what_it_hands_over_whole_and_not_what_it_only_names() -> None:
    shown = {"fqn": f"{PID}::knowledge/note/aaa", "type": "note", "title": "Small",
             "content": "short body"}
    named = {"fqn": f"{PID}::knowledge/note/bbb", "type": "note", "title": "Huge",
             "content": "x" * 400_000}
    out = _fmt_brief(_brief(shown, named))
    assert "<knowledge_omitted" in out, "the huge entry must be named, not handed over"
    assert safe_identifiers_from_rendered(out) == [safe_identifier(shown["fqn"])], out[-600:]


def test_the_fqn_travels_from_the_graph_to_both_renders() -> None:
    """The fixtures above say `fqn` is the full form; the producers are asked, not trusted.

    Both reads project `k.fqn`, which the graph stores project-qualified, and the brief's
    item crosses rag-service and the gateway schema by that name.
    """
    from api_gateway.schemas.enforcement import KnowledgeItemSchema
    from graph_service.domain.knowledge.queries import GET_KNOWLEDGE_CYPHER, KNOWLEDGE_FOR_BRIEFING_CYPHER
    from rag_service.servicer import _knowledge_item  # noqa: PLC2701

    assert "k.fqn AS fqn" in GET_KNOWLEDGE_CYPHER
    assert "k.fqn AS fqn" in KNOWLEDGE_FOR_BRIEFING_CYPHER
    assert _knowledge_item({"fqn": FULL}).fqn == FULL
    assert "fqn" in KnowledgeItemSchema.model_fields
