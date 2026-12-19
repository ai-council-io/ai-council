"""BR-3.3c-2c: `list_knowledge` says when part of the reader's view is read whole rather than as of the commit it
stands on (ADR-233) — on a full page and on an empty one, with the server's reason.

The reason is the producer's (`graph_service.domain.knowledge.listing.list_knowledge`, `cutoff_unknown`, from
`visibility.ReadScope.cutoff_unknown`) carried by the gateway's own model, so a key the model does not declare is
dropped here as it would be on the wire.

WHAT TURNS THESE RED: the gateway model not declaring the key; the header or the body of either page shape not
carrying it; the reason rendered unescaped; the notice appearing when every line was cut.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

from api_gateway.schemas.knowledge import KnowledgeListResponse
from mcp_server.tools.knowledge_tool import _format_knowledge_list

ENTRY: dict[str, Any] = {
    "fqn": "p::knowledge/note/aaa", "type": "note", "title": "Federation design", "format": "markdown",
}
REASON = "no fork with main has been recorded yet; the reader's base on main: <not placed> & waiting"


def _listed(entries: list[dict[str, Any]], cutoff_unknown: str) -> dict[str, Any]:
    """What the gateway hands the tool: the producer's envelope through the gateway's own model."""
    return KnowledgeListResponse.model_validate({
        "entries": entries, "total": len(entries), "has_more": False, "cutoff_unknown": cutoff_unknown,
    }).model_dump()


def _header(out: str) -> str:
    return out.split(">", 1)[0]


class TestAFullPage:
    def test_names_the_reason_in_the_header_and_the_body(self) -> None:
        out = _format_knowledge_list(_listed([ENTRY], REASON))
        assert 'cutoff_unknown="true"' in _header(out)
        notice = ET.fromstring(out[out.index("<cutoff_unknown>"):out.index("</cutoff_unknown>") + 17])
        assert REASON in (notice.text or ""), "the reason arrives whole and escaped"

    def test_says_nothing_when_every_line_was_cut(self) -> None:
        out = _format_knowledge_list(_listed([ENTRY], ""))
        assert "cutoff_unknown" not in out


class TestAnEmptyPage:
    def test_names_the_reason_in_the_header_and_the_body(self) -> None:
        out = _format_knowledge_list(_listed([], REASON))
        assert 'cutoff_unknown="true"' in _header(out)
        assert "Some branch history could not be verified" in out
        assert "&lt;not placed&gt; &amp; waiting" in out

    def test_says_nothing_when_every_line_was_cut(self) -> None:
        assert "cutoff_unknown" not in _format_knowledge_list(_listed([], ""))
