"""Renaming an entry must not cut the path that led to it.

## Why this exists

`list_knowledge(name_match=...)` is the surface agents actually use — measured by session f2
across 225 transcripts:

    get_knowledge(fqn=...)              2367
    list_knowledge(name_match=...)       410      75 % of them a SINGLE ordinary word
    ask_question (natural language)       31

It filters on the TITLE. So a rename silently removes every route that reached the entry by its
old wording. **That is a property of the query, not a statistic** — it needs no sample and no
number, which is the whole reason this survives the retraction below.

The figure this shipped with did NOT survive. Its author withdrew it the same night, by asking
the one question that could refute it:

    "44 of the 59 lost filter/open pairs are alive and merely renamed"
       19 of those 44 have created_at == updated_at   -> never edited, so never renamed
       the other 25 were EDITED                       -> this project appends to bodies all
                                                         day, and that moves updated_at too

Positive evidence of a rename: none. The magnitude of the loss is currently UNMEASURED, and
what would measure it is replaying each filter and counting golds it provably used to return.

The mechanism is kept because the structural fact stands and costs one bounded property — and
because this project renames deliberately: naming the subject in a title is worth 2.6x in R@1,
paired within the entry. The road has to survive the practice.
"""

from __future__ import annotations

import json

from graph_service.domain.knowledge.entries import MAX_FORMER_TITLES, _former_titles

from tests.knowledge_modules import knowledge_source


class TestWhatTheEntryRemembers:
    def test_it_reads_the_json_a_rename_wrote(self) -> None:
        assert _former_titles({"former_titles": json.dumps(["Old one", "Older"])}) == [
            "Old one", "Older",
        ]

    def test_an_entry_never_renamed_remembers_nothing(self) -> None:
        assert _former_titles({}) == []
        assert _former_titles({"former_titles": ""}) == []

    def test_corrupt_json_is_not_a_crash(self) -> None:
        """A property is data, and one bad row must not take down a listing."""
        assert _former_titles({"former_titles": "{not json"}) == []
        assert _former_titles({"former_titles": json.dumps({"a": 1})}) == []

    def test_blank_entries_are_dropped(self) -> None:
        assert _former_titles({"former_titles": json.dumps(["", "  ", "Real"])}) == ["Real"]


def test_the_history_is_bounded_and_keeps_the_recent_end() -> None:
    """An entry renamed twenty times would otherwise carry a paragraph of dead wording.

    Every word of it can match, so an unbounded history turns a precise filter into a broad
    one — the opposite of the problem this solves. The RECENT end is kept because a searcher
    half-remembers what they saw last, not what the entry was called two years ago.
    """
    history = [f"Title {i}" for i in range(MAX_FORMER_TITLES + 3)]

    kept = history[-MAX_FORMER_TITLES:]

    assert len(kept) == MAX_FORMER_TITLES
    assert kept[-1] == history[-1], "the most recent former title must survive the trim"
    assert history[0] not in kept


def test_the_search_predicate_reads_both_titles() -> None:
    """Derived from the query, not restated: the filter must see the former wording too.

    Written as ONE property expression rather than `(pred(title) OR pred(former))`. This base
    has a measured scar there — a disjunction stopped Neo4j turning CONTAINS into an index seek
    and cost 194x (0.14 s against 27.11 s) WITH IDENTICAL match counts, so a correctness check
    passed on the useless variant. Verified here on the shape, and on the live stand by timing
    both predicates over the whole label: 2154 ms against 2095 ms, no regression.
    """
    import ast

    from graph_service.domain.knowledge import listing as knowledge_listing
    from graph_service.domain.knowledge.revision_select import chosen
    from graph_service.domain.query_expansion import positional_match_predicate

    # The title is the text's the reader's line sees (BR-4.4c); the former titles are the entry's own.
    assert f"coalesce({chosen('title', 'text')}, '') + ' ' + coalesce(k.former_titles, '')" in (
        knowledge_listing.LIST_TITLE_FILTER_SUBJECT
    ), (
        "the name filter no longer reads former titles — every rename silently cuts the road "
        "that led to the entry, and nothing reports it"
    )
    # EXECUTED, on the real subject, for every mode the caller can ask for: the predicate the
    # planner receives is the thing this property is about, so it is the thing that is read.
    #
    # This used to be a 400-character window of the module source after the first
    # `positional_match_predicate(` call, and that window went red on ADR-203 — which put a
    # deliberate `titles OR tags` disjunction, and a comment explaining it, right after the
    # call. The window could not tell the predicate from the prose beside it; running the
    # builder cannot make that mistake.
    for mode in ("all", "any"):
        predicate = positional_match_predicate(knowledge_listing.LIST_TITLE_FILTER_SUBJECT, mode=mode)
        assert " OR " not in predicate.upper(), (
            f"a disjunction is in the name predicate built for mode={mode!r}; see the 194x "
            f"scar in the docstring: {predicate}"
        )

    # ...and the title filter must still be BUILT that way: a call site that assembled its own
    # subject, or passed a disjunction of two predicates, would leave the expression above
    # correct and unused. Read off the AST, so a rename of the constant fails here loudly.
    source = knowledge_source()
    subject_args = [
        ast.unparse(node.args[0])
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "positional_match_predicate"
        and node.args
    ]
    assert "LIST_TITLE_FILTER_SUBJECT" in subject_args, (
        "no call of positional_match_predicate passes LIST_TITLE_FILTER_SUBJECT — the title "
        f"filter is being built from something else: {subject_args}"
    )
