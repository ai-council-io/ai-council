"""The provisional layer finally has a reader, and it must not read as knowledge (AF-3).

Automatic capture (AM-11.2) and the history seed (AM-11.3) write machine-assembled drafts.
Until now `include_provisional` existed only inside graph-service and was exposed by nothing —
no proto field, no REST parameter, no tool argument — so every draft ever written was visible
to nobody. Seeding a project's whole history into a layer with no reader is a producer without
a consumer, not a feature.

Two properties, and the second matters as much as the first:

* asking for drafts SHOWS them, with where they came from, so a reviewer can go and read the
  merge request rather than judging assembled text on its own;
* a draft is never mistakable for knowledge. It carries its label beside the title, because a
  marker further down is one a skimming reader steps over — and the entire reason the layer
  exists is that unreviewed machine output must not be trusted.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from mcp_server.tools.knowledge_tool import list_knowledge

from tests.unit.gateway_double import gateway_double

DRAFT: dict[str, object] = {
    "fqn": "p::knowledge/changelog/aaa",
    "type": "changelog",
    "title": "Cap the convention payload by relevance",
    "format": "markdown",
    "provisional_until": "2026-08-29T10:00:00+00:00",
    "provisional_expired": False,
    "source": "seed",
    "work_ref": "https://forge/mr/10",
}

TRUSTED: dict[str, object] = {
    "fqn": "p::knowledge/decision/bbb",
    "type": "decision",
    "title": "ADR-061: knowledge lives in git branches",
    "format": "markdown",
    "source": "session",
}


def _client(entries: list[dict[str, object]]) -> AsyncMock:
    """The two questions this road asks, in the order it asks them.

    `{"branch": ""}` is what the gateway returns when nobody measured — the road
    these tests describe. Left unanswered it came back as a truthy coroutine that
    `_observed_branch` turned into a branch NAME, so every test below ran the
    branch-scoped road instead of the one it asserts about.
    """
    return gateway_double(
        get_session_branch={"branch": ""},
        list_knowledge={
            "entries": entries, "total": len(entries), "has_more": False,
        },
    )


async def _render(entries: list[dict[str, object]], **kwargs: object) -> tuple[str, AsyncMock]:
    client = _client(entries)
    with (
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        patch(
            "mcp_server.tools.knowledge_tool.resolve_project",
            AsyncMock(return_value="pid"),
        ),
        patch("mcp_server.tools.knowledge_tool.resolve_repo", AsyncMock(return_value="")),
        patch("mcp_server.tools.knowledge_tool.current_task_id", return_value=""),
    ):
        return await list_knowledge(project="p", **kwargs), client  # type: ignore[arg-type]


class TestAskingForDraftsReachesTheGraph:
    async def test_the_flag_travels_to_the_read(self) -> None:
        _out, client = await _render([DRAFT], include_drafts=True)
        assert client.list_knowledge.await_args.kwargs["include_drafts"] is True

    async def test_the_default_asks_for_knowledge_only(self) -> None:
        """The control case: nobody is served drafts by accident."""
        _out, client = await _render([TRUSTED])
        assert client.list_knowledge.await_args.kwargs["include_drafts"] is False


class TestADraftIsNeverMistakableForKnowledge:
    async def test_a_draft_is_labelled_unreviewed(self) -> None:
        out, _client = await _render([DRAFT], include_drafts=True)
        assert "UNREVIEWED DRAFT" in out

    async def test_a_trusted_entry_carries_no_such_label(self) -> None:
        """Without this the test above passes on a renderer that labels everything."""
        out, _client = await _render([TRUSTED], include_drafts=True)
        assert "UNREVIEWED" not in out

    async def test_a_lapsed_draft_says_so_rather_than_vanishing(self) -> None:
        """Hiding it from a reader who asked for drafts would be a soft delete."""
        lapsed = {**DRAFT, "provisional_expired": True}
        out, _client = await _render([lapsed], include_drafts=True)
        assert "EXPIRED" in out
        assert str(DRAFT["title"]) in out


class TestTheDraftSaysWhereItCameFrom:
    async def test_the_origin_and_the_merge_request_are_rendered(self) -> None:
        """A reviewer promotes a draft by reading the work, not the assembled text."""
        out, _client = await _render([DRAFT], include_drafts=True)
        assert 'source="seed"' in out
        assert "https://forge/mr/10" in out

    async def test_a_seeded_draft_is_distinguishable_from_a_watched_merge(self) -> None:
        """`seed` came out of history at onboarding; `mr` from a merge we watched."""
        out, _client = await _render(
            [{**DRAFT, "source": "mr"}], include_drafts=True,
        )
        assert 'source="mr"' in out


class TestAnEmptyAnswerSaysWhichSurfaceWasAsked:
    async def test_an_empty_draft_listing_is_not_confusable_with_an_empty_base(self) -> None:
        out, _client = await _render([], include_drafts=True)
        assert "drafts" in out

    async def test_an_empty_ordinary_listing_stays_as_it_was(self) -> None:
        out, _client = await _render([])
        assert "drafts" not in out
