"""An empty listing must not state a falsehood about the base.

Under branch scoping, "no title carries that word" can be false: the titles exist, the
producer filtered them out by branch, and the sentence reported the filter's effect as a
fact about the knowledge base. Sessions 0d and f2 reproduced it independently on
`name_match="verbatim"` — two live entries carry it in their titles, on
`research/associative-memory` — and sized it: 326 words carry a title on a non-default
branch and none on a default one.

This is worse than an unhelpful hint. A bad suggestion costs a retry; a wrong answer ends
the search, because the reader has been told the thing does not exist.
"""
from __future__ import annotations

import inspect
import re
from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.knowledge.listing import ListingLayers

FILTERS: dict[str, Any] = {
    "entry_type": "", "include_deleted": False, "name_match": "verbatim",
    "tags": [], "since": "", "limit": 20, "offset": 0,
    "branch_predicate": "ANY(b IN branches WHERE b IN $visible)",
    "layers": ListingLayers(),
}


async def _run(
    mock_repo: AsyncMock, *, entries: list[dict[str, Any]], scope_filtered: bool,
    total: int, branches: list[list[str]], scoped_total: int = 0,
    filters: dict[str, Any] | None = None, unproven: tuple[str, ...] = (),
) -> dict[str, Any]:
    """`total` is the UNSCOPED count; what the reader is told is `total - scoped_total`.
    `unproven` answers the third read — which hiding branches have a merge into the default
    nobody could prove (`UNPROVEN_MERGES_CYPHER`)."""
    from graph_service.domain.knowledge.listing import _matches_outside_branch_scope

    mock_repo.query.side_effect = [
        [{"total": total}],
        [{"branches": b} for b in branches],
        [{"name": name} for name in unproven],
    ]
    return await _matches_outside_branch_scope(
        mock_repo, entries=entries, scope_filtered=scope_filtered,
        scoped_total=scoped_total,
        params={"pid": "p", "uid": ""}, filters=filters if filters is not None else FILTERS,
    )



# A remedy printed in prose looks like `tool_name(arg=`.
_MENTION = re.compile(r"\b([a-z_][a-z0-9_]*)\s*\(\s*([a-z_][a-z0-9_]*)\s*=")


def _assert_the_reader_is_given_a_callable_next_step(rendered: str) -> None:
    """The sentence must offer a call, and every argument it names must exist on the tool.

    DERIVED, not pinned to a spelling, and that is the whole point: these two tests used to
    assert the literal `list_knowledge(branch="*")`. When `branch` was removed from every MCP
    tool the server started refusing it by field name, so the renderers were corrected to
    `all_branches` — and both tests went red for the CORRECTION rather than for a defect. A
    test that pins the wording of a remedy cannot tell a rename from a regression.

    Not a duplicate of `test_a_hint_names_an_argument_the_tool_accepts.py`, which sweeps string
    LITERALS in the tools package by AST. This reads the sentence the renderer actually
    produced, so it also covers a remedy assembled at runtime, which no AST sweep can see.
    """
    from mcp_server.server import mcp

    found = _MENTION.findall(rendered)
    assert found, (
        "the qualification names no next step at all — a reader told their view is partial "
        f"and not told how to widen it is worse off than one told nothing: {rendered!r}"
    )
    tools = mcp._tool_manager._tools  # noqa: SLF001
    assert "list_knowledge" in tools, "the live registry is empty — this would pass on nothing"
    assert any(name == "list_knowledge" for name, _ in found), (
        f"the way past branch scope is a listing argument, and none is named: {rendered!r}"
    )
    for name, arg in found:
        tool = tools.get(name)
        if tool is None:
            continue
        fn = getattr(tool, "fn", tool)
        fn = getattr(fn, "__wrapped__", fn)
        assert callable(fn), f"{name} is registered as something with no signature"
        params = set(inspect.signature(fn).parameters)
        assert arg in params, (
            f"{name}({arg}=...) is printed to the reader and refused by the tool by field "
            f"name; {name} accepts {sorted(params)}"
        )

@pytest.fixture
def mock_repo() -> AsyncMock:
    return AsyncMock()


@pytest.mark.asyncio
async def test_it_reports_the_matches_the_branch_scope_hid(mock_repo: AsyncMock) -> None:
    out = await _run(
        mock_repo, entries=[], scope_filtered=True, total=2,
        branches=[["research/associative-memory"], ["research/associative-memory"]],
    )

    assert out["out_of_scope"] == {
        "total": 2, "branches": ["research/associative-memory"], "branches_total": 1,
        "unproven": [],
    }


@pytest.mark.asyncio
async def test_it_asks_the_same_builder_with_only_the_branch_predicate_removed(
    mock_repo: AsyncMock,
) -> None:
    """A hand-written second query would answer a slightly different question, and the
    discrepancy would read as a defect in the scoping rather than in the explanation."""
    from graph_service.domain.knowledge.listing import UNPROVEN_MERGES_CYPHER

    await _run(mock_repo, entries=[], scope_filtered=True, total=1,
               branches=[["develop"]])

    # The third read asks about the hiding BRANCHES, not for matches, so it is not a page.
    listings = [call[0][0] for call in mock_repo.query.call_args_list
                if call[0][0] != UNPROVEN_MERGES_CYPHER]
    assert len(listings) == 2, "the hidden matches are counted and listed — two reads of the page"
    for cypher in listings:
        assert FILTERS["branch_predicate"] not in cypher
        # Every OTHER filter is still applied — this is the same page, minus one predicate.
        assert "name_positions" in cypher


@pytest.mark.asyncio
async def test_a_full_page_is_told_its_view_is_partial(mock_repo: AsyncMock) -> None:
    """The later half of the same defect, and the quieter one.

    A reader holding an empty page is already puzzled and goes looking. A reader holding a
    FULL page is not: they believe the rows are the base. That reader is the curator — it
    lists with no filter and no branch, and reports what it got as `stats.total`. Measured
    2026-08-24: 1 036 in the default view against 1 097 across all branches, so 61 entries
    were never curated and the report's denominator was wrong by exactly them (AF-214).
    """
    out = await _run(mock_repo, entries=[{"fqn": "x"}], scope_filtered=True,
                     total=1097, scoped_total=1036, branches=[["develop"]])

    assert out["out_of_scope"]["total"] == 61


@pytest.mark.asyncio
async def test_an_unscoped_read_says_nothing(mock_repo: AsyncMock) -> None:
    """Control: with no branch scope applied, emptiness IS a fact about the base."""
    out = await _run(mock_repo, entries=[], scope_filtered=False,
                     total=2, branches=[["develop"]])

    assert out == {}
    mock_repo.query.assert_not_called()


@pytest.mark.asyncio
async def test_nothing_anywhere_says_nothing(mock_repo: AsyncMock) -> None:
    """Control: the honest empty answer must stay honest and stay short."""
    out = await _run(mock_repo, entries=[], scope_filtered=True, total=0, branches=[])

    assert out == {}


@pytest.mark.asyncio
async def test_an_unfiltered_listing_reports_the_count_without_buying_names(
    mock_repo: AsyncMock,
) -> None:
    """The curator's exact call: no filter, no branch, a full page.

    It gets the NUMBER — enough to know the view is partial — and no branch names. Naming
    branches answers "switch to which one", which is only actionable for a reader who got
    nothing; buying it here would put a second query on the first call of every agent turn.
    """
    out = await _run(
        mock_repo, entries=[{"fqn": "x"}], scope_filtered=True,
        total=1097, scoped_total=1036, branches=[["develop"]],
        filters={**FILTERS, "name_match": "", "tags": []},
    )

    assert out["out_of_scope"] == {"total": 61, "branches": [], "branches_total": 0}
    # One COUNT, never the page: the names were not fetched.
    assert mock_repo.query.call_count == 1


@pytest.mark.asyncio
async def test_a_scope_that_hides_nothing_says_nothing(mock_repo: AsyncMock) -> None:
    """Control, and the one that keeps this from becoming a permanent hedge: where the
    reader's branches hold everything, the listing must carry no qualification at all."""
    out = await _run(mock_repo, entries=[{"fqn": "x"}], scope_filtered=True,
                     total=1036, scoped_total=1036, branches=[["develop"]])

    assert out == {}


class TestTheRenderedSentence:
    """The seam: the producer's key must change what the READER is told."""

    def test_the_claim_is_qualified_and_the_branch_is_named(self) -> None:
        from mcp_server.tools.knowledge_tool import _format_knowledge_list

        rendered = _format_knowledge_list({
            "entries": [], "total": 0, "offset": 0, "limit": 20,
            "name_match": "verbatim", "word_in_bodies": 92,
            "out_of_scope": {
                "total": 2, "branches": ["research/associative-memory"],
                "branches_total": 1,
            },
        })

        assert "no title on the branches you are reading carries that word" in rendered
        assert "2 entries DO match this filter on research/associative-memory" in rendered
        _assert_the_reader_is_given_a_callable_next_step(rendered)

    def test_without_the_key_the_plain_claim_stands(self) -> None:
        """Control: where the base really does not carry the word, the answer is unchanged
        — the qualification must not become a permanent hedge on a true statement."""
        from mcp_server.tools.knowledge_tool import _format_knowledge_list

        rendered = _format_knowledge_list({
            "entries": [], "total": 0, "offset": 0, "limit": 20,
            "name_match": "verbatim", "word_in_bodies": 92,
        })

        assert "no title carries that word" in rendered
        assert "branch" not in rendered.lower()

    @pytest.mark.parametrize("total", [1, 2, 7])
    def test_every_clause_agrees_with_the_count(self, total: int) -> None:
        """One match is the COMMON case for a rare word — the very case this sentence exists
        for — so the sentence has to be readable at n=1, not only at n=2.

        Derived from the count rather than from the expected string: a test that pinned the
        finished sentence would be written by whoever wrote the sentence, and would agree
        with it however it disagrees with itself. Four clauses inflect (noun, verb, the
        passive, the pronoun); asserting on one of them is what let "1 entry DO match … and
        were excluded … returns them" ship and be delivered before anyone read it aloud.
        """
        from mcp_server.tools.knowledge_tool import _out_of_scope_hint

        sentence = _out_of_scope_hint({
            "out_of_scope": {"total": total, "branches": ["b"], "branches_total": 1},
        })
        singular = {"entry", "DOES", "was", "returns it."}
        plural = {"entries", "DO", "were", "returns them."}
        words = set(re.findall(r"[A-Za-z]+\.?", sentence)) | {
            m for m in ("returns it.", "returns them.") if m in sentence
        }

        wrong = (plural if total == 1 else singular) & words
        assert not wrong, f"n={total} rendered {sorted(wrong)}: {sentence!r}"
        assert (singular if total == 1 else plural) <= words, sentence

    def test_a_zero_total_is_not_rendered(self) -> None:
        """Control: the producer omits the key rather than sending a zero, and the renderer
        must not resurrect it as "0 entries DO match"."""
        from mcp_server.tools.knowledge_tool import _format_knowledge_list

        rendered = _format_knowledge_list({
            "entries": [], "total": 0, "offset": 0, "limit": 20,
            "name_match": "verbatim", "word_in_bodies": 92,
            "out_of_scope": {"total": 0, "branches": [], "branches_total": 0},
        })

        assert "DO match" not in rendered
        assert "no title carries that word" in rendered


class TestAFullPageSaysWhoseViewItIs:
    """The seam for the non-empty half: the producer's count must change what a reader
    holding rows is told. Without it, `total` reads as the size of the base and there is
    nothing anywhere to suggest otherwise."""

    ENTRY = {"fqn": "p::knowledge/note/x", "type": "note", "title": "T", "tags": []}

    def _render(self, **extra: object) -> str:
        from mcp_server.tools.knowledge_tool import _format_knowledge_list

        return _format_knowledge_list({
            "entries": [self.ENTRY], "total": 1036, "offset": 0, "limit": 20, **extra,
        })

    def test_the_header_carries_the_count(self) -> None:
        """On the header, not only in prose: a caller computing anything from `total` is
        code, and code does not read sentences."""
        rendered = self._render(
            out_of_scope={"total": 61, "branches": [], "branches_total": 0},
        )

        assert 'outside_branch_scope="61"' in rendered

    def test_the_line_says_the_total_is_a_view(self) -> None:
        rendered = self._render(
            out_of_scope={"total": 61, "branches": [], "branches_total": 0},
        )

        assert "61 further entries live on branches you are not reading" in rendered
        assert "the size of your VIEW, not of the base" in rendered
        _assert_the_reader_is_given_a_callable_next_step(rendered)

    def test_a_page_whose_scope_hides_nothing_carries_no_qualification(self) -> None:
        """Control, and the point of it: a hedge printed on every listing would be ignored
        within a day, and would be wrong on every project with one branch."""
        rendered = self._render()

        assert "outside_branch_scope" not in rendered
        assert "branch_scope>" not in rendered

    def test_a_zero_is_not_resurrected(self) -> None:
        """Control: the producer omits the key rather than sending a zero."""
        rendered = self._render(
            out_of_scope={"total": 0, "branches": [], "branches_total": 0},
        )

        assert "outside_branch_scope" not in rendered

    @pytest.mark.parametrize(("hidden", "right", "wrong"), [
        (1, ("entry lives", "and is not"), ("entries live", "and are not")),
        (2, ("entries live", "and are not"), ("entry lives", "and is not")),
    ])
    def test_the_sentence_agrees_with_its_own_count(
        self, hidden: int, right: tuple[str, ...], wrong: tuple[str, ...],
    ) -> None:
        """One hidden entry is not a corner: a project with a single feature branch open
        produces exactly that, and the sentence leads the answer.

        Asserted on the clauses that INFLECT, not on bare words: the invariant tail carries
        `is` and `it` for its own reasons, and a token check over the whole line fails on
        correct English — which is how a test ends up rewriting a working sentence.
        """
        rendered = self._render(
            out_of_scope={"total": hidden, "branches": [], "branches_total": 0},
        )
        head = rendered.split("<branch_scope>", 1)[1].split(" — so ")[0]

        for token in wrong:
            assert token not in head, f"n={hidden} rendered {token!r}: {head!r}"
        for token in right:
            assert token in head, f"n={hidden} missing {token!r}: {head!r}"


class TestTheOpeningSentenceIsNotRefutedByItsOwnAnswer:
    """`count="0"` … "No matching entries." … and then two real entries, two clauses later.

    The same shape this base spent the day measuring in knowledge bodies — verdict first,
    refutation below — reproduced by session 0d in a tool result. A first sentence that says
    "nothing" reads finished, and 36 of 62 recovery episodes end with the searcher leaving.
    """

    ENTRY = {"fqn": "p::knowledge/note/x", "type": "note", "title": "The recall trigger",
             "tags": ["attention"]}

    def _render(self, **extra: object) -> str:
        from mcp_server.tools.knowledge_tool import _format_knowledge_list

        return _format_knowledge_list({
            "entries": [], "total": 0, "offset": 0, "limit": 20,
            "name_match": "attention", "word_in_bodies": 13, **extra,
        })

    def test_it_leads_with_what_is_delivered(self) -> None:
        rendered = self._render(entries_by_tag=[self.ENTRY, {**self.ENTRY, "fqn": "p::y"}])

        head = rendered.split(">", 1)[1][:80]
        assert "2 entries are listed below" in head
        assert "No matching entries" not in rendered

    def test_the_delivery_gets_its_own_attribute(self) -> None:
        """`count`/`total` keep meaning "matched the FILTER" — a caller computing pagination
        from them must not silently receive a handover in the number."""
        rendered = self._render(entries_by_tag=[self.ENTRY])

        assert 'count="0"' in rendered
        assert 'handed_over="1"' in rendered
        assert "1 entry is listed below" in rendered

    def test_a_genuinely_empty_answer_still_says_so(self) -> None:
        """Control: the negative lead is right when nothing is handed over, and must stay."""
        rendered = self._render()

        assert "No matching entries." in rendered
        assert "handed_over" not in rendered


class TestNoAnswerOpensWithEmptinessWhileCarryingEntries:
    """The invariant, proposed by f2 and derived from the RENDERED answer.

    Not a list of cases: the shapes are generated, every combination is rendered, and the
    rule is checked against what came out. A test that enumerated the situations would be
    written by the same author who forgot one.

    The size is a PROJECTION, not an observed rate, and its author corrected it within the
    hour: of 40 single words drawn from what agents have historically filtered on, 16 would
    land in this shape of answer TODAY. How often a real query meets it is unknown. An earlier
    form of this line read "40 % of empty answers contradict themselves", which stated a
    forecast as an observation.

    The companion figure ("48 % leave after an empty answer, so they never reach the body")
    was withdrawn outright by the same author: that 48 % was measured on answers whose bodies
    were empty, so there was nothing to leave. What stands is the qualitative argument — a
    reader who acts on the first sentence does not see the body — and the two-line
    reproduction, which needs no count. A defect of existence does not become smaller because
    it recurs less often.
    """

    EMPTINESS_WORDS = ("no ", "none", "nothing", "0 entries", "empty")
    ENTRY = {"fqn": "p::knowledge/note/x", "type": "note", "title": "T", "tags": ["attention"]}

    @staticmethod
    def _opening(rendered: str) -> str:
        return rendered.split(">", 1)[1].lstrip()[:60].lower()

    @pytest.mark.parametrize("with_tags", [True, False])
    @pytest.mark.parametrize("with_branch", [True, False])
    @pytest.mark.parametrize("with_bodies", [True, False])
    @pytest.mark.parametrize("with_retired", [True, False])
    def test_the_opening_matches_whether_anything_is_carried(
        self, with_tags: bool, with_branch: bool, with_bodies: bool, with_retired: bool,
    ) -> None:
        from mcp_server.tools.knowledge_tool import _format_knowledge_list

        data: dict[str, Any] = {
            "entries": [], "total": 0, "offset": 0, "limit": 20, "name_match": "attention",
        }
        if with_tags:
            data["entries_by_tag"] = [self.ENTRY, {**self.ENTRY, "fqn": "p::y"}]
        if with_branch:
            data["out_of_scope"] = {
                "total": 2, "branches": ["research/associative-memory"], "branches_total": 1,
            }
        if with_bodies:
            data["word_in_bodies"] = 13
        if with_retired:
            data["deleted_matches"] = 1

        rendered = _format_knowledge_list(data)
        opening = self._opening(rendered)
        carries_entries = "<by_tag_entry" in rendered

        if carries_entries:
            assert not any(opening.startswith(w) for w in self.EMPTINESS_WORDS), (
                f"answer carries entries but opens with {opening!r}"
            )
            assert "listed below" in opening
        else:
            # Control, and it matters as much: where nothing is carried, the answer must
            # still say so plainly. A hedge on a true emptiness is its own smaller lie.
            assert any(opening.startswith(w) for w in self.EMPTINESS_WORDS), (
                f"answer carries nothing but opens with {opening!r}"
            )
