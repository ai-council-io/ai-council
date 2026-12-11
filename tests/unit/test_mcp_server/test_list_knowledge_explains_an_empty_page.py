"""An empty multi-word listing must not read as "the project knows nothing" (AF-30).

`list_knowledge` is the FIRST call of a KB-first turn, so its empty answer is the one an agent
is most likely to act on wrongly: "no matching entries" gets taken for a fact about the
project, and the next thing built is a parallel to something that already exists. AF-30 made
the title filter conjunctive, which is what makes its non-empty answers precise — and makes an
honest empty answer more frequent. So the reason travels with it.

The renderer never re-splits the query. The words and the looser count both arrive from the
server, because a second expansion implementation living here would be free to tell the caller
about a different question than the one graph-service answered.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from mcp_server.tools.knowledge_tool import list_knowledge

from tests.unit.gateway_double import gateway_double


async def _render(payload: dict[str, object], **kwargs: object) -> str:
    # `{"branch": ""}` is what the gateway returns when nobody measured, and it
    # is the road these tests are about: no branch, so no branch scoping. Left
    # bare it answered with a truthy coroutine and they ran the other road.
    client = gateway_double(list_knowledge=payload, get_session_branch={"branch": ""})
    with (
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        patch(
            "mcp_server.tools.knowledge_tool.resolve_project",
            AsyncMock(return_value="pid"),
        ),
        patch("mcp_server.tools.knowledge_tool.resolve_repo", AsyncMock(return_value="")),
        patch("mcp_server.tools.knowledge_tool.current_task_id", return_value=""),
    ):
        return await list_knowledge(project="p", **kwargs)  # type: ignore[arg-type]


class TestTheEmptyPageCarriesItsReason:
    async def test_it_states_the_conjunction_and_the_looser_count(self) -> None:
        out = await _render(
            {
                "entries": [], "total": 0, "has_more": False,
                "partial_total": 7, "name_words": ["response", "budget"],
            },
            name_match="response budget",
        )
        assert 'partial_total="7"' in out
        assert "every word: response, budget" in out
        assert "7 entries match at least one of them" in out

    async def test_one_partial_match_is_not_pluralised(self) -> None:
        """A count printed as "1 entries" is the tell of a message nobody read."""
        out = await _render(
            {"entries": [], "total": 0, "partial_total": 1, "name_words": ["a", "b"]},
            name_match="a b",
        )
        assert "1 entry match" in out
        assert "1 entries" not in out

    async def test_without_a_looser_reading_nothing_extra_is_claimed(self) -> None:
        """Server says nothing → renderer says nothing. No hint invented locally."""
        out = await _render(
            {"entries": [], "total": 0, "has_more": False},
            name_match="frobnicator widget",
        )
        assert "partial_total" not in out
        assert "at least one" not in out
        assert "No matching entries." in out

    async def test_a_single_word_query_gets_no_conjunction_lecture(self) -> None:
        """One word cannot have a looser reading, so the server sends no words at all."""
        out = await _render({"entries": [], "total": 0}, name_match="budget")
        assert "every word" not in out

    async def test_the_drafts_scope_marker_still_survives(self) -> None:
        """The two explanations are independent: which surface, and why it was empty."""
        out = await _render(
            {
                "entries": [], "total": 0,
                "partial_total": 3, "name_words": ["response", "budget"],
            },
            name_match="response budget", include_drafts=True,
        )
        assert 'scope="drafts+knowledge"' in out
        assert 'partial_total="3"' in out


class TestPaginationIsOfferedAgain:
    async def test_a_partial_page_says_where_to_continue(self) -> None:
        """`has_more` was being dropped one hop earlier; this is the reader that needs it.

        Live before the fix: `shown="2" total="6"` with no continuation, because the gateway's
        response model did not declare the key (see
        `tests/unit/api_gateway/test_knowledge_list_envelope_survives_the_gateway.py`).
        """
        entry: dict[str, object] = {
            "fqn": "p::knowledge/note/a", "type": "note", "title": "budget one",
            "format": "markdown", "linked_count": 0,
        }
        out = await _render(
            {"entries": [entry, entry], "total": 6, "has_more": True, "offset": 0},
            name_match="budget", limit=2,
        )
        assert 'shown="2" total="6" offset="0" next_offset="2"' in out
