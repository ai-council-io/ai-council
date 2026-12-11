"""An INFERRED anchor the write itself measured as unrescuable is not stored (AF-212).

## The shape of the rule, and why it has three cases rather than one

`infer_patterns_from_text` runs only when the author supplied no anchors, so everything it
produces is the system's own output — and `_link_and_record` judges it in the same call. Three
distinctions carry the whole decision, and a gate that tests one of them proves nothing:

    inferred + topic_word / invalid   dropped   cannot become correct later
    inferred + no_match               KEPT      a class written minutes ago binds after analysis
    AUTHORED + anything               KEPT      intent is reported, never silently edited

Dropping `no_match` would delete precisely the guesses most likely to be right about work in
progress — this project has a separate finding for anchors that cannot reach uncommitted code.
Dropping an author's pattern would edit their words and tell them nothing.

## Why the withdrawal is announced

`guesses_dropped` travels in the write result. A repair the author cannot see is
indistinguishable from an inference that never happened, and the next reader "fixes" the absence
by writing the same dead pattern out by hand.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from graph_service.domain.anchors import AnchorResult
from graph_service.domain.knowledge import anchoring as knowledge_anchoring
from graph_service.domain.knowledge import delivery_report as knowledge_delivery_report
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.pattern_bindings import (
    BOUND,
    INVALID_PATTERN,
    NO_MATCH,
    TOPIC_WORD,
    LinkOutcome,
    PatternBinding,
)

PID = "11111111-1111-1111-1111-111111111111"


def _repo() -> Any:
    repo = AsyncMock()
    repo.upsert_node = AsyncMock()

    async def dispatch(cypher: str, **_params: Any) -> list[dict[str, Any]]:
        return []

    repo.query.side_effect = dispatch
    return repo


def _outcome(*pairs: tuple[str, str]) -> LinkOutcome:
    """A measurement of each pattern, with the counts its verdict implies."""
    counts = {BOUND: 3, TOPIC_WORD: 400, NO_MATCH: 0, INVALID_PATTERN: 0}
    return LinkOutcome(
        linked=sum(1 for _, v in pairs if v == BOUND),
        bindings=tuple(
            PatternBinding(pattern=p, matched=counts[v], verdict=v) for p, v in pairs
        ),
    )


async def _create(
    *, guesses: list[str] | None, authored: list[str] | None, outcome: LinkOutcome,
) -> tuple[dict[str, Any], Any]:
    repo = _repo()
    # One linker for every module of the write road that reads it: the guess is relinked by
    # `delivery_report._drop_unrescuable_guesses`, a draft re-anchored by `anchoring`.
    link = AsyncMock(return_value=outcome)
    with (
        patch.object(knowledge_entries, "infer_patterns_from_text", return_value=list(guesses or []),
        ),
        patch.object(knowledge_entries, "_link_and_record", link),
        patch.object(knowledge_delivery_report, "_link_and_record", link),
        patch.object(knowledge_anchoring, "_link_and_record", link),
        patch.object(knowledge_entries, "_anchor_new_entry",
            # The real (empty) result, not a hand-listed stand-in: a stand-in names the fields its
            # author remembered, and the first field added later broke eight tests at once.
            AsyncMock(return_value=AnchorResult()),
        ),
    ):
        result = await knowledge_entries.create_knowledge(
            repo, PID, "note", "t", "body", affected_patterns=authored,
        )
    return result, repo


def _stored_patterns(repo: Any) -> list[str] | None:
    """What the entry ended up carrying, read from the calls the write actually made."""
    for call in reversed(repo.query.await_args_list):
        if "SET k.affected_patterns" in call.args[0]:
            return json.loads(call.kwargs["patterns"])
    for call in repo.upsert_node.await_args_list:
        props = call.args[2] if len(call.args) > 2 else call.kwargs.get("props", {})
        if "affected_patterns" in props:
            return json.loads(props["affected_patterns"])
    return None


class TestAnUnrescuableGuessIsWithdrawn:
    @pytest.mark.asyncio
    async def test_an_overbroad_guess_does_not_stay_on_the_entry(self) -> None:
        result, repo = await _create(
            guesses=["servicer", "graph_service.domain.knowledge"], authored=None,
            outcome=_outcome(("servicer", TOPIC_WORD),
                             ("graph_service.domain.knowledge", BOUND)),
        )

        assert _stored_patterns(repo) == ["graph_service.domain.knowledge"], (
            "a guess measured over the precision cap delivers nothing and gets worse as the "
            f"graph grows; got {_stored_patterns(repo)}"
        )
        assert [d["pattern"] for d in result["guesses_dropped"]] == ["servicer"], (
            "a withdrawal the author cannot see is indistinguishable from an inference that "
            f"never ran; got {result.get('guesses_dropped')}"
        )

    @pytest.mark.asyncio
    async def test_a_guess_that_cannot_compile_goes_too(self) -> None:
        result, repo = await _create(
            guesses=["a.b", "*["], authored=None,
            outcome=_outcome(("a.b", BOUND), ("*[", INVALID_PATTERN)),
        )
        assert _stored_patterns(repo) == ["a.b"]
        assert [d["verdict"] for d in result["guesses_dropped"]] == [INVALID_PATTERN]


class TestWhatMustSurvive:
    @pytest.mark.asyncio
    async def test_a_guess_that_matched_nothing_is_kept(self) -> None:
        """The case that carries the rule: a class written minutes ago is not in the graph."""
        result, repo = await _create(
            guesses=["JustWrittenService"], authored=None,
            outcome=_outcome(("JustWrittenService", NO_MATCH)),
        )

        assert _stored_patterns(repo) == ["JustWrittenService"], (
            "matching nothing today is not the same as never matching — dropping it would "
            "delete the guesses most likely to be right about work in progress"
        )
        assert result["guesses_dropped"] == []

    @pytest.mark.asyncio
    async def test_an_authors_own_overbroad_pattern_is_never_dropped(self) -> None:
        """Intent is reported, not edited. Same verdict, opposite treatment."""
        result, repo = await _create(
            guesses=None, authored=["servicer"],
            outcome=_outcome(("servicer", TOPIC_WORD)),
        )

        assert _stored_patterns(repo) == ["servicer"], (
            "the author wrote this; withdrawing it silently edits their words and teaches "
            f"them nothing; got {_stored_patterns(repo)}"
        )
        assert result["guesses_dropped"] == []
        assert result["patterns_inferred"] is False

    @pytest.mark.asyncio
    async def test_a_healthy_guess_survives_untouched(self) -> None:
        """Control: a rule that dropped everything inferred would pass the first two tests."""
        result, repo = await _create(
            guesses=["graph_service.domain.knowledge"], authored=None,
            outcome=_outcome(("graph_service.domain.knowledge", BOUND)),
        )
        assert _stored_patterns(repo) == ["graph_service.domain.knowledge"]
        assert result["guesses_dropped"] == []
        assert result["patterns_inferred"] is True


@pytest.mark.asyncio
class TestSayingNothingAndSayingNoAnchors:
    """`affected_patterns=[]` is an ANSWER, and it used to be indistinguishable from silence.

    Every surface on the create path collapsed the two — the MCP tool's `_to_list(None)`
    returns `[]`, the REST schema defaulted to `[]`, and this function asked
    `if not affected_patterns:` before guessing. So an author who said "bind this entry to
    nothing" got anchors guessed out of their prose, and the guess reads exactly like their
    own answer to every reader downstream.

    The same distinction `cited_files` already makes here: an empty list records "this entry
    cites nothing", a different claim from "nobody said yet".
    """

    async def test_silence_still_gets_a_guess(self) -> None:
        """The control, and the behaviour that must not change: an author who said nothing
        gets anchors inferred, which is how an entry reaches any file at all."""
        result, repo = await _create(
            guesses=["p/guessed"], authored=None, outcome=_outcome(("p/guessed", BOUND)),
        )

        assert _stored_patterns(repo) == ["p/guessed"]
        assert result["patterns_inferred"] is True

    async def test_an_empty_list_is_taken_at_its_word(self) -> None:
        result, repo = await _create(
            guesses=["p/guessed"], authored=[], outcome=_outcome(),
        )

        assert _stored_patterns(repo) == [], "the guess ran over an explicit 'no anchors'"
        assert result["patterns_inferred"] is False

    async def test_named_anchors_are_used_as_given(self) -> None:
        """The third state. Without it, a change that treated every non-None as empty would
        satisfy the two above."""
        result, repo = await _create(
            guesses=["p/guessed"], authored=["p/mine"], outcome=_outcome(("p/mine", BOUND)),
        )

        assert _stored_patterns(repo) == ["p/mine"]
        assert result["patterns_inferred"] is False
