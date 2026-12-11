"""A revision conflict (ADR-233 BR-D5) is said in one set of words on every surface an agent reads an entry by —
`get_knowledge`, `list_knowledge`, `brief_me_on` and the Read hook, a held entry's address line included — with what
knowledge review found about the two texts when it has answered (BR-4.6c).

The entry is graph-service's shape (`reads._entry_summary` puts ``revision_conflict`` on it, `claim_delivery` puts
``revision_conflict_review`` beside it), pushed through the real hops: rag-service's constructor of the wire item, the
gateway's mapper and response models, the renderers. `test_a_revision_conflict_is_told_wherever_the_entry_is_read_neo4j`
drives the same from a real graph.

WHAT TURNS THESE RED: a surface not saying it, or saying it in other words; a hop dropping the address or the verdict;
an entry with no conflict marked.
"""

from __future__ import annotations

from typing import Any

from api_gateway.routes.enforcement import _knowledge_item as gateway_item  # noqa: PLC2701 — the brief's gateway hop
from api_gateway.schemas.enforcement import BriefMeOnResponse
from api_gateway.schemas.knowledge import KnowledgeListResponse
from mcp_server.hook_delivery import file_context
from mcp_server.tools.enforcement import _fmt_brief  # noqa: PLC2701 — the renderer an agent reads
from mcp_server.tools.knowledge_tool import _format_knowledge_entry, _format_knowledge_list  # noqa: PLC2701
from mcp_server.tools.revision_marks import conflict_sentence
from rag_service.servicer import _knowledge_item as rag_item  # noqa: PLC2701 — the brief's rag-service hop

PID = "8d1f2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
METHOD = "python_function/ai-council.services.api.routes.Router.get"
RIVAL = f"{PID}::knowledge/note/plan@2"
REVIEW = {"relation": "disputes", "what": "one names the retry limit the other drops",
          "answered_at": "2026-12-09T10:00:00+00:00", "request": f"{PID}::claim-review/r1"}


def _entry(name: str, **marks: Any) -> dict[str, Any]:  # noqa: ANN401 — the marks graph-service puts on an entry
    return {
        "fqn": f"{PID}::knowledge/note/{name}", "type": "note", "title": f"{name} title",
        "content": f"BODY-{name} text", "content_hash": f"h-{name}", "matched_by": ["Router.get"],
        "branches": ["main"], **marks,
    }


CONFLICTED = _entry("plan", revision_conflict=RIVAL, revision_conflict_review=REVIEW)
SAYS = conflict_sentence(CONFLICTED)


def test_the_sentence_names_the_other_text_and_what_review_found() -> None:
    assert f'get_knowledge("{RIVAL}")' in SAYS
    assert "the two texts contradict each other" in SAYS and REVIEW["what"] in SAYS
    assert conflict_sentence(_entry("plan", revision_conflict=RIVAL)).startswith("Two branches edited")
    assert conflict_sentence(_entry("design")) == ""


def test_get_knowledge_says_it_above_the_body() -> None:
    out = _format_knowledge_entry(CONFLICTED["fqn"], CONFLICTED)

    assert SAYS in out and out.index(SAYS) < out.index("BODY-plan")


def test_the_listing_badges_the_row_and_says_it_through_the_gateway_model() -> None:
    data = KnowledgeListResponse.model_validate({"entries": [CONFLICTED, _entry("design")], "total": 2}).model_dump()

    out = _format_knowledge_list(data)

    assert "<title> [REVISION CONFLICT]plan title</title>" in out
    assert "<title>design title</title>" in out, "the control: an entry with no conflict carries no badge"
    assert out.count(SAYS) == 1


def test_the_brief_says_it_through_rag_and_the_gateway() -> None:
    items = [gateway_item(rag_item(e)).model_dump() for e in (CONFLICTED, _entry("design"))]
    data = BriefMeOnResponse.model_validate({
        "target_fqn": f"{PID}::{METHOD}", "target_type": "Function", "knowledge": items,
    }).model_dump()

    out = _fmt_brief(data)

    assert (items[0]["revision_conflict"], items[0]["revision_conflict_review"]) == (RIVAL, REVIEW)
    assert (items[1]["revision_conflict"], items[1]["revision_conflict_review"]) == (None, None)
    assert out.count(SAYS) == 1 and out.index(SAYS) < out.index("BODY-plan")


class TestTheHook:
    def test_every_way_the_hook_names_an_entry_says_it(self) -> None:
        assert file_context._mark_lines(CONFLICTED) == [f"    {SAYS}"]  # noqa: SLF001
        assert SAYS in file_context._history_clause(CONFLICTED)  # noqa: SLF001
        assert file_context._mark_lines(_entry("design")) == []  # noqa: SLF001

    def test_a_held_entry_s_address_line_says_it(self) -> None:
        row = {"fqn": CONFLICTED["fqn"], "type": "note", "title": "plan title", "revision_conflict": RIVAL,
               "revision_conflict_review": REVIEW}

        assert SAYS in file_context._held_line(row)  # noqa: SLF001
        assert "Two branches" not in file_context._held_line({**row, "revision_conflict": ""})  # noqa: SLF001
