"""The human's search box asks graph-service the question an agent asks (AF-118).

`name_match` is where the spelling variants and the one-required-position-per-word
conjunction live (AF-30). An agent typing `k8s` reaches an entry titled `kubernetes`;
until the Knowledge page carried the parameter, a person typing the same thing reached
nothing, because the page filtered a loaded list on the client with a plain substring.

## What this file gates, and what it deliberately does not

The sibling `test_knowledge_list_envelope_survives_the_gateway.py` already computes the
expected key set by EXECUTING the domain function, and proves the response model carries
everything it returns — `partial_total`, `name_words`, `word_in_tags`, the handed-over
tagged entries. That work predates this item and is not repeated here.

What nothing gated is the hop in front of it: **that the route accepts the filter and
puts it on the wire**. Drop `name_match=name_match` from the request the route builds and
every test in that sibling file stays green, because none of them go through a route —
while the page above goes quietly inert and answers every search with the whole listing.

## Why the corpus supplies the questions

The questions are read from `tests/reference/corpora/knowledge_listing_precision.json`,
the corpus the listing benchmark scores. Not for its gold answers — this is a transport
test and knows nothing about relevance — but so the surface a person uses is exercised
with the phrases the surface an agent uses is measured on, rather than with a phrase
invented here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.listing_layers import LayersAsked
from api_gateway.reader_at import ReaderAt
from api_gateway.routes.knowledge import list_knowledge

PID = "11111111-1111-1111-1111-111111111111"

CORPUS_PATH = (
    Path(__file__).resolve().parents[3]
    / "reference"
    / "corpora"
    / "knowledge_listing_precision.json"
)


def _corpus_questions() -> list[str]:
    payload = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    questions = [q["question"] for q in payload["questions"] if q.get("question")]
    # A population that came back empty would make every parametrised case below
    # vacuous while the file still reported green.
    assert questions, "the corpus declares no questions to drive this surface with"
    return questions


def _request(payload: dict[str, Any] | None = None) -> MagicMock:
    body = payload if payload is not None else {"entries": [], "total": 0, "by_type": {}}
    pool = MagicMock()
    pool.graph = AsyncMock()
    pool.graph.list_knowledge = AsyncMock(
        return_value=type("R", (), {"json_payload": json.dumps(body)})(),
    )
    pool.state = AsyncMock()

    request = MagicMock()
    request.app.state.grpc_pool = pool
    request.state.user_id = "u-1"
    return request


async def _sent(request: MagicMock) -> Any:
    call = request.app.state.grpc_pool.graph.list_knowledge.await_args
    assert call is not None, "the route never reached graph-service"
    return call.args[0]


@pytest.mark.asyncio
class TestTheFilterReachesGraphService:
    @pytest.mark.parametrize("question", _corpus_questions())
    async def test_every_corpus_question_arrives_verbatim(self, question: str) -> None:
        request = _request()

        await list_knowledge(request, PID, name_match=question)

        sent = await _sent(request)
        # Verbatim: the route must not trim, lower-case or re-split. The split is
        # graph-service's, and a second one here would be free to describe a
        # different question than the one that gets answered.
        assert sent.name_match == question

    async def test_an_unsearched_listing_carries_no_filter(self) -> None:
        # The control. Without it the assertion above passes on a route that
        # hardcodes a filter, and "the parameter is forwarded" would be
        # indistinguishable from "something is always sent".
        request = _request()

        await list_knowledge(request, PID)

        sent = await _sent(request)
        assert sent.name_match == ""

    async def test_the_filter_is_carried_alongside_the_other_narrowings(self) -> None:
        # A person searches WITHIN a type, a branch and a drafts choice. A route
        # that forwarded the filter by dropping its neighbours would answer the
        # right question about the wrong population.
        request = _request()

        await list_knowledge(
            request,
            PID,
            type="decision",
            name_match="response budget",
            reader=ReaderAt(branch="fix/some-branch"),
            layers=LayersAsked(include_drafts=True),
        )

        sent = await _sent(request)
        assert sent.name_match == "response budget"
        assert sent.type == "decision"
        assert sent.branch == "fix/some-branch"
        assert sent.include_provisional is True


@pytest.mark.asyncio
class TestTheAnswerReachesTheReader:
    async def test_the_account_of_an_empty_page_is_returned_to_the_caller(self) -> None:
        # The envelope's survival THROUGH THE MODEL is the sibling file's subject.
        # What is checked here is that this route hands the whole domain answer
        # back rather than picking fields out of it — the human's page reads
        # exactly these keys to explain why it has nothing to show.
        explained = {
            "entries": [],
            "total": 0,
            "by_type": {},
            "name_words": ["disk", "cleanup"],
            "partial_total": 14,
            "word_hits": [
                {"word": "disk", "entries": 13},
                {"word": "cleanup", "entries": 1},
            ],
            "word_in_bodies": 27,
            "word_in_tags": [{"tag": "disk-cleanup", "entries": 3}],
            "titles_out_of_script": {
                "count": 38, "query_scripts": ["latin"], "tagged": 38, "tagged_in_query_scripts": 38,
            },
            "deleted_matches": 2,
        }
        request = _request(explained)

        result = await list_knowledge(request, PID, name_match="disk cleanup")

        for key, value in explained.items():
            assert result[key] == value, f"the route dropped {key}"


@pytest.mark.asyncio
class TestMyDraftsReachGraphService:
    """ADR-167 / the 2026-09-25 client question: the Knowledge page asks for the caller's own
    drafts across every branch. Two narrowings with different meanings travel side by side, so
    each is asserted apart — a route that mapped one onto the other would pass either alone."""

    async def test_only_my_drafts_is_forwarded_with_the_wide_branch(self) -> None:
        request = _request()

        await list_knowledge(request, PID, reader=ReaderAt(branch="*"), layers=LayersAsked(only_my_drafts=True))

        sent = await _sent(request)
        assert sent.only_my_drafts is True
        assert sent.branch == "*"
        assert sent.include_provisional is False
        # The caller's identity is what "my" means; without it the narrowing matches nothing.
        assert sent.caller_user_id == "u-1"

    async def test_an_ordinary_listing_does_not_narrow_to_drafts(self) -> None:
        """Control: the flag is sent only when asked for."""
        request = _request()

        await list_knowledge(request, PID)

        assert (await _sent(request)).only_my_drafts is False
