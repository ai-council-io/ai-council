"""A replacement delivered where the code names nothing of it says why it is there (R-KR-25).

graph-service puts ``inherited_from`` on an entry it delivers only because, on the reader's line, it
replaces an entry the code does name (`claim_delivery.deliver`). Every surface after it must keep the
key and say it: the hook beside the body, the brief above it and on an entry it only names; rag's
top-ten must not spend a place on it (it takes the replaced entry's place, and goes with it).

The proto hop and the gateway's schema are driven for real: the item is built by rag-service's own
projection (`servicer._knowledge_item`), read back by the gateway's (`routes.enforcement`), validated
by its response model and rendered by MCP's `_fmt_brief`.
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from api_gateway.routes.enforcement import _knowledge_item as gateway_item
from api_gateway.schemas.enforcement import BriefMeOnResponse
from mcp_server.hook_delivery import file_context
from mcp_server.tools.enforcement import _fmt_brief
from mcp_server.tools.formatters import fmt_inherited, inherited_sentence
from rag_service.enforcement import _top_with_inherited
from rag_service.servicer import _knowledge_item as rag_item

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
PID = "8d1f2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
OLD = {"fqn": f"{PID}::knowledge/note/old", "title": "How retries work"}
OTHER = {"fqn": f"{PID}::knowledge/note/older", "title": "Retries, first take"}

pytestmark = pytest.mark.requirement("R-KR-25")


def _hook() -> ModuleType:
    """The Read hook's renderer — mcp-server's own since HK-1.2 (`hook_delivery.file_context`)."""
    return file_context


def _entry(name: str, **extra: Any) -> dict[str, Any]:  # noqa: ANN401
    return {
        "fqn": f"{PID}::knowledge/note/{name}", "type": "note", "title": f"{name} title",
        "content": f"BODY-{name}", "content_hash": f"h-{name}", "matched_by": [], "branches": ["main"],
        **extra,
    }


@pytest.mark.parametrize("replaced", [[OLD], [OLD, OTHER]], ids=["one", "two"])
def test_the_hook_and_mcp_say_one_sentence(replaced: list[dict[str, str]]) -> None:
    assert _hook()._told({"inherited_from": replaced}) == [inherited_sentence(replaced)]  # noqa: SLF001
    assert OLD["fqn"] in inherited_sentence(replaced)


def test_the_sentence_claims_only_what_review_found() -> None:
    """KR-41: review found a supersession — in whole or in part, its words say which — not that the
    entry this code names is gone."""
    assert inherited_sentence([OLD]) == (
        "Delivered here because review found it supersedes, on your line, an entry this code names: "
        f"«How retries work» ({OLD['fqn']})."
    )


def test_the_hook_says_it_beside_the_body_and_on_a_named_line() -> None:
    hook = _hook()
    entry = _entry("new", inherited_from=[OLD])

    beside = hook._mark_lines(entry)  # noqa: SLF001
    named = hook._history_clause(entry)  # noqa: SLF001

    assert any(inherited_sentence([OLD]) in line for line in beside)
    assert inherited_sentence([OLD]) in named
    assert hook._mark_lines(_entry("plain")) == [], "an entry found by its own anchors got a line"  # noqa: SLF001


def test_the_brief_carries_it_from_rag_through_the_gateway_to_the_element() -> None:
    """Every hop for real: rag's projection, the gateway's, its response model, MCP's renderer."""
    shown = gateway_item(rag_item(_entry("new", inherited_from=[OLD])))
    plain = gateway_item(rag_item(_entry("plain")))
    data = BriefMeOnResponse.model_validate({
        "target_fqn": f"{PID}::python_function/x", "target_type": "Function",
        "knowledge": [shown.model_dump(), plain.model_dump()],
    }).model_dump()

    rendered = _fmt_brief(data)

    assert shown.inherited_from == [OLD], "the gateway's projection dropped the field"
    assert plain.inherited_from is None
    assert f'<inherits replaces="{OLD["fqn"]}">' in rendered
    assert rendered.count("<inherits") == 1, "an entry found by its own anchors was said to inherit"
    assert fmt_inherited(_entry("plain")) == []


def test_rag_s_top_ten_keeps_a_replacement_with_the_entry_it_replaces() -> None:
    """graph-service puts each replacement right before what it replaces; the brief's cut counts the
    entries found by their own anchors, and a replacement goes with its entry — kept or cut."""
    b = _entry("b", inherited_from=[OLD])
    a, c, e = _entry("a"), _entry("c"), _entry("e")
    d = _entry("d", inherited_from=[{"fqn": e["fqn"], "title": "e"}])

    kept = _top_with_inherited([b, a, c, d, e], 2)

    assert [x["fqn"].rsplit("/", 1)[-1] for x in kept] == ["b", "a", "c"], (
        "a replacement spent a place of the top, or outlived the entry it replaces"
    )
