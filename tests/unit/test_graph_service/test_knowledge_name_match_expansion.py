"""`list_knowledge(name_match=…)` — expansion on a surface that cannot rank (AM-4.2, AF-30).

The roadmap names the lexical part of search, and knowledge titles are the half of it this
programme is actually about: an agent asking for what the project knows about `k8s` found
nothing when every entry says `kubernetes`. Same one-string `CONTAINS`, same gap.

## What this file used to claim, and what measuring it showed

It used to argue that leaving the listing ordered by recency cost almost nothing, "because
any of those newer entries answers the question that was asked". That premise was false, and
the live base said so plainly:

```
list_knowledge(name_match="response budget")
→ Turn budget measures silence, not lifetime …
→ T9.5 budget enforcement architecture …
→ ListPointHashes is paginated — no unbounded unary responses …
(7 entries, 0 of them containing both words)
```

Splitting a multi-word query into words is only sound with a rank to push a one-word match
below a whole-phrase one (that is AM-4.8, and `search_entities` has it). This listing has no
rank, so the split had nothing holding it — and every row of that answer was a false
positive nothing marked as one.

## The repair is the FILTER, and the order is left exactly as it was

A multi-word query is a conjunction: every word must appear in the title, any order, each
word satisfiable by its own spellings. Precision then comes from the predicate rather than
from sorting, which is why recency — the declared contract of this listing, read newest-first
by the UI, the curator and `brief_me_on` — needs no adjustment at all. The earlier decision
to keep chronological order was right; only its justification was wrong.
"""

from __future__ import annotations

from graph_service.domain.knowledge.listing import (
    LIST_TITLE_FILTER_SUBJECT,
    ListingLayers,
    _build_list_knowledge_cypher,
)
from graph_service.domain.knowledge.queries import KNOWLEDGE_CONTRADICTIONS_PROJECTION
from graph_service.domain.knowledge.revision_select import CHOICE_IS_LIVE, REVISED_TEXT
from graph_service.domain.query_expansion import (
    MAX_EXPANDED_TERMS,
    expand_positions,
    positional_match_predicate,
)

#: The property the title filter reads. Not `toLower(k.title)`: a rename would otherwise
#: cut every path that reached the entry by its old wording, and on 180 real filter/open
#: pairs renames are the DOMINANT loss — 44 of the 59 filters that stopped returning what
#: the agent opened point at entries that are alive and merely renamed, against 15 deleted.
#: One concatenated expression rather than a disjunction: this base measured a 194x plan
#: collapse from an OR in a Cypher predicate, with identical match counts.
_TITLE_PROPERTY = LIST_TITLE_FILTER_SUBJECT

_STRICT = positional_match_predicate(_TITLE_PROPERTY)
_LOOSE = positional_match_predicate(_TITLE_PROPERTY, mode="any")


def _build(name_match: str) -> tuple[str, str]:
    return _build_list_knowledge_cypher(
        entry_type="",
        include_deleted=False,
        name_match=name_match,
        tags=[],
        since="",
        limit=20,
        offset=0,
    )


class TestTheTitleFilterIsAConjunction:
    def test_every_word_of_the_query_must_match(self) -> None:
        """`all(... any(...))`: all positions, any spelling within a position."""
        page, count = _build("response budget")
        assert _STRICT in page
        assert _STRICT in count, (
            "the count query lost the filter, so `total` would not match the page"
        )

    def test_the_conjunction_is_what_a_one_word_match_cannot_satisfy(self) -> None:
        """The mutation that reintroduces the defect is one word wide, so name it.

        `any(pos IN …)` instead of `all(pos IN …)` is exactly the seven-false-positive
        answer recorded in this module's docstring.
        """
        page, _count = _build("response budget")
        assert _LOOSE not in page

    def test_a_single_word_query_keeps_todays_behaviour(self) -> None:
        """One position: `all` over one element is the same predicate `any` was."""
        assert expand_positions("k8s") == (("k8s", "kubernetes"),)
        page, _count = _build("k8s")
        assert _STRICT in page

    def test_the_page_and_count_queries_agree_on_the_filter(self) -> None:
        """They share one WHERE body; a divergence shows up as a wrong `total`."""
        page, count = _build("k8s")
        assert ("name_positions" in page) == ("name_positions" in count)

    def test_no_filter_means_no_term_condition(self) -> None:
        page, count = _build("")
        assert "name_positions" not in page
        assert "name_positions" not in count

    def test_a_whitespace_only_filter_does_not_become_a_condition(self) -> None:
        """`CONTAINS "   "` used to match nearly every multi-word title.

        A conjunction over zero positions is worse still: `all()` over an empty list is
        vacuously TRUE, so it would return the entire project. Treating it as no filter at
        all is the only reading that is not a surprise.
        """
        page, _count = _build("   ")
        assert "name_positions" not in page

    def test_the_ordering_is_left_chronological(self) -> None:
        """Documented above: recency is this listing's contract, and it still holds."""
        page, _count = _build("k8s")
        # The supersession beside each row orders another entry's texts inside its own subquery: not the page's.
        page = page.replace(KNOWLEDGE_CONTRADICTIONS_PROJECTION, "[] AS contradictions")
        # So do the choice of the entry's own text and the line's deletion it judges (BR-4.4c).
        page = page.replace(CHOICE_IS_LIVE, "true").replace(REVISED_TEXT, "null")
        order_by = page[page.index("ORDER BY"):]
        assert "rank" not in order_by, (
            "a relevance rank was added to a listing whose callers expect newest-first"
        )
        assert "k.updated_at DESC" in order_by

    def test_the_other_filters_are_untouched(self) -> None:
        page, _count = _build_list_knowledge_cypher(
            entry_type="decision",
            include_deleted=True,
            name_match="k8s",
            tags=["infra"],
            since="2026-01-01",
            limit=20,
            offset=0,
        )
        assert "k.type = $type" in page
        assert "$since" in page
        assert "$tag_needles" in page, "the tag filter (its needles come from `tag_needles`)"
        assert "$name_positions" in page
        assert "k.deleted_at IS NULL" not in page


class TestTheLooseCountAsksADifferentQuestion:
    """The hint on an empty page must count entries under the SAME visibility rules.

    A looser count built by a second query would drift — branch scope, draft filtering and
    the provisional guard all live in the shared WHERE body, and a hint promising entries the
    caller may not read is worse than no hint.
    """

    def test_the_two_modes_differ_by_one_word_and_share_the_parameter(self) -> None:
        assert _STRICT.replace("all(pos IN", "any(pos IN", 1) == _LOOSE
        assert "$name_positions" in _LOOSE

    def test_the_loose_count_keeps_every_other_filter(self) -> None:
        filters = {
            "entry_type": "decision",
            "include_deleted": False,
            "name_match": "response budget",
            "tags": ["infra"],
            "since": "2026-01-01",
            "limit": 20,
            "offset": 0,
            "branch_predicate": "k.fqn IN $scope_fqns",
            "layers": ListingLayers(exclude_ticket_history=True),
        }
        _page, strict_count = _build_list_knowledge_cypher(**filters)
        _loose_page, loose_count = _build_list_knowledge_cypher(
            **filters, name_match_mode="any",
        )
        assert strict_count.replace(_STRICT, _LOOSE) == loose_count, (
            "the loose count differs from the strict one somewhere other than the "
            "title predicate, so the hint would count a different set of entries"
        )


class TestTheParametersMatchTheQuery:
    """A condition referencing an unbound parameter is a runtime Neo4j error.

    Worth pinning: the builder and the caller decide independently whether the filter
    applies, exactly as they already did for `name_match`.
    """

    def test_the_caller_binds_positions_whenever_the_builder_emits_them(self) -> None:
        for probe in ("k8s", "", "   ", "config", "response budget"):
            page, _count = _build(probe)
            emitted = "$name_positions" in page
            bound = bool(expand_positions(probe))
            assert emitted == bound, (
                f"{probe!r}: builder emitted={emitted} but the caller would "
                f"bind={bound}, which is an unbound-parameter error at query time"
            )


class TestTheCapNeverLoosensTheQuestion:
    """The term cap bounds what expansion INVENTS, never what the caller typed.

    Dropping a position would turn "both words" into "one word" — the query silently
    widened by a resource limit, which is the defect this block exists to remove, arriving
    through the back door.
    """

    def test_a_query_longer_than_the_cap_keeps_all_of_its_words(self) -> None:
        words = [f"word{i}" for i in range(MAX_EXPANDED_TERMS + 4)]
        positions = expand_positions(" ".join(words))
        assert len(positions) == len(words)
        assert [position[0] for position in positions] == words

    def test_variants_are_what_gets_given_up_first(self) -> None:
        # Every word here expands (config → configuration, db → database, …), so the cap
        # binds; the words survive and the totals stay bounded.
        query = "config db repo svc env msg auth authz impl init mgr ctx pkg"
        positions = expand_positions(query)
        assert [position[0] for position in positions] == query.split()
        assert sum(len(position) for position in positions) <= max(
            MAX_EXPANDED_TERMS, len(positions),
        )
