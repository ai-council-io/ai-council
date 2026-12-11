"""The write report prints branch names unsplit (AF-322, reader side).

The producer side is pinned in
`tests/unit/test_graph_service/test_a_branch_name_survives_the_write_report.py`. This file is
the other half of the same seam: given what graph-service actually emits, the rendered report
must carry the name whole.

The renderer used to apply `split("/", 1)[-1]` in three places to strip a repository segment.
Two of the three values never had one — `anchor_request_ignored` is the caller's own argument,
and the upsert path's `anchored_branches` is `b.name` — so the split removed a real segment of
any name containing a slash, which every `fix/…`, `feat/…` and `release/…` branch does.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.tools import knowledge_tool
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.knowledge_tool import _render_stored

SLASHED = "fix/agent-memory-adoption-defects"


def _client(*, similar: list[dict[str, Any]] | None = None) -> AsyncMock:
    """A client whose every call returns what the real one returns.

    ``find_similar_knowledge`` is stubbed even though this file is about branch names, and
    that is deliberate. An unstubbed ``AsyncMock`` hands back a ``MagicMock``; iterating it
    raises; the renderer's ``except Exception`` around the duplicate search catches it and
    ``logger.debug`` carries it away. Every test here stayed green and honest about names —
    and the whole similar-entries path silently could not run, so nothing in this file could
    have failed if it broke. A handler written so an optional lookup cannot sink the main
    answer will just as happily hide a mock returning garbage.
    """
    client = AsyncMock()
    client.list_knowledge = AsyncMock(
        return_value={"entries": [], "total": 0, "has_more": False},
    )
    client.find_similar_knowledge = AsyncMock(
        return_value={"results": list(similar or [])},
    )
    # A neighbour's body, as `GET /knowledge/{fqn}` returns it — the same text as the entry rendered
    # below, so a neighbour above the title bar IS a duplicate: the check reads it (defect 7a99f9e4).
    client.get_knowledge = AsyncMock(return_value={"content": "body"})
    return client


async def _render(
    result: dict[str, Any], *, similar: list[dict[str, Any]] | None = None,
) -> str:
    base: dict[str, Any] = {
        "fqn": "p::knowledge/decision/x", "linked_count": 0, "upserted": False,
    }
    client = _client(similar=similar)
    with patch.object(knowledge_tool, "get_client", return_value=client):
        return await _render_stored(
            client, "pid", {**base, **result},
            title="t", content="body", entry_type="decision", patterns=[],
            resolution=AnchorResolution(
                anchors=[{"repo_id": "r", "branch": SLASHED, "commit_sha": ""}],
                warning="",
            ),
        )


class TestTheNameIsNotTrimmed:
    @pytest.mark.asyncio
    async def test_a_refused_request_is_shown_as_the_caller_spelled_it(self) -> None:
        text = await _render({"anchor_request_ignored": [SLASHED]})

        assert SLASHED in text, (
            "the caller reads this line to recognise their own request; showing "
            f"'agent-memory-adoption-defects' names a branch that does not exist. Got:\n{text}"
        )

    @pytest.mark.asyncio
    async def test_where_it_landed_keeps_every_segment(self) -> None:
        text = await _render({"anchored_branches": [SLASHED]})

        assert SLASHED in text, f"got:\n{text}"

    @pytest.mark.asyncio
    async def test_a_failure_names_the_repository_it_failed_in(self) -> None:
        """A failure is per (repository, branch) — which one refused is the next question."""
        text = await _render({
            "anchor_failures": [{"branch": f"repo-1/{SLASHED}", "reason": "missing"}],
        })

        assert f"repo-1/{SLASHED}" in text, (
            f"the same branch name can exist in several repositories; got:\n{text}"
        )


class TestTheControl:
    @pytest.mark.asyncio
    async def test_a_plain_name_renders_as_itself(self) -> None:
        """Without this, a renderer that printed a constant would pass everything above."""
        text = await _render({"anchored_branches": ["stable"]})
        assert "stable" in text


class TestTheWithdrawnGuessesReachTheAuthor:
    """`guesses_dropped` is rendered where it is read, not merely produced (AF-212).

    graph-service withdraws an inferred anchor it measured as unrescuable. A withdrawal the
    author cannot see is indistinguishable from an inference that never ran, and the next
    reader "fixes" the absence by writing the same dead pattern out by hand.
    """

    @pytest.mark.asyncio
    async def test_the_dropped_pattern_and_its_reason_are_both_shown(self) -> None:
        text = await _render({
            "patterns_inferred": True,
            "guesses_dropped": [{"pattern": "servicer", "matched": 400,
                                 "verdict": "topic_word"}],
        })

        assert "servicer" in text, f"the author cannot fix what is not named; got:\n{text}"
        assert "topic_word" in text, (
            f"'withdrawn' without the reason reads as a bug in the tool; got:\n{text}"
        )

    @pytest.mark.asyncio
    async def test_nothing_withdrawn_says_nothing_about_withdrawals(self) -> None:
        """Control: a renderer that always printed the note would pass the test above."""
        text = await _render({"patterns_inferred": True, "guesses_dropped": []})

        assert "withdrawn" not in text, f"got:\n{text}"
        assert "inferred from the title and body" in text, (
            f"the inference itself is still reported; got:\n{text}"
        )


class TestTheDuplicateSearchIsActuallyRunning:
    """The control for the fixture above — see :func:`_client`.

    Without it, stubbing ``find_similar_knowledge`` is an unverifiable claim: the swallowed
    exception and a genuinely empty result read identically from outside. This says the path
    executes and its output reaches the author, so a later change that breaks the search fails
    HERE instead of being absorbed by the handler that exists to protect the main answer.
    """

    async def test_a_likely_duplicate_reaches_the_author(self) -> None:
        out = await _render({}, similar=[{
            "fqn": "p::knowledge/decision/twin",
            "title": "The same thing, written yesterday",
            "type": "decision",
            "score": 0.97,
        }])
        assert "likely_duplicates" in out
        assert "The same thing, written yesterday" in out

    async def test_nothing_similar_says_nothing(self) -> None:
        """The other half: an empty result must not render a duplicate warning."""
        assert "likely_duplicates" not in await _render({})
