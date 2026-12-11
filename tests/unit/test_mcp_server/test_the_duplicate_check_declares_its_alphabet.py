"""`similar_entries` is the vector search, and the vector search has an alphabet. Say so.

`store_knowledge` answers a writer with `likely_duplicates` and `similar_entries`. Both come from
the same index `ask_question` queries, built by a model that represents one writing system — so the
duplicate check **cannot see across that boundary in either direction.**

`ask_question` declares this in its own answer (`rag_service.evidence_answer.language_limit_note`).
This surface did not, and this is the surface where the consequence lands: a writer shown a clean
list concludes there is no duplicate, and writes one.

Measured 2026-08-25 by two sessions independently:

    one question, two scripts     10 sources and 15 sources, intersection ZERO
    a pair of entries on one      written after both authors were shown four similar entries,
    subject, ru and en            every one of them in the author's own script

The interesting half is not that the index is monolingual — that is a known, documented, measured
limit with an open item against it (AF-273). It is that **one search wore two wrappers and only one
of them was honest.** So the check below is a cross-surface one: the two wrappers must reach the
same verdict about the same text, because a caution that appears in one place and not the other for
one entry is worse than no caution at all.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

import pytest
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import model_for
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from mcp_server.tools import knowledge_tool
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.duplicate_check import similarity_query_text
from mcp_server.tools.knowledge_tool import _render_stored, _similarity_blind_spot
from rag_service.evidence_answer import language_limit_note

#: Titles that decide the behaviour, not a sample of pretty ones.
_CYRILLIC = "Гейт, зелёный по совпадению: четыре измеренных способа проверить ничего"
_LATIN = "A green check whose subject never arrived"
_CYRILLIC_WITH_IDENTIFIERS = "grep_code отвечает про прозу, а не про снимок анализа"
_MIXED = "linked_count против grep_code"
_NO_LETTERS = "2026-08-25 :: 154/151"
_GREEK = "Μια πράσινη πύλη που δεν έλεγξε τίποτα"

#: The registry as shipped, read before any test pins it.
_SHIPPED_KNOWLEDGE_MODEL = model_for(KNOWLEDGE_COLLECTION)


@pytest.fixture(autouse=True)
def _a_monolingual_index(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every caution here is about a knowledge index registered for ONE writing system.

    Since KC-2.26 the shipped index is `multilingual-e5-large`, which covers both scripts, and both
    surfaces say nothing (the last test). The caution stays for any monolingual model, so the
    tests pin the knowledge collection to the default `bge-small-en-v1.5` — the model the
    measurement above was taken on — rather than read whatever the registry names today.
    """
    monkeypatch.delitem(embedding_model._MODEL_BY_COLLECTION, KNOWLEDGE_COLLECTION, raising=False)  # noqa: SLF001


def test_a_title_the_index_cannot_represent_gets_told_so() -> None:
    lines = _similarity_blind_spot(_CYRILLIC)

    assert lines, (
        "a Cyrillic title was answered with a duplicate check that cannot match Cyrillic, and "
        "the answer said nothing — which is what produced two entries on one subject"
    )
    body = lines[0]
    assert "similarity_blind_spot" in body
    assert "NOT evidence that no entry on this subject exists" in body, (
        "the sentence must refuse the inference the reader is about to make, not merely "
        "describe the index"
    )
    assert "list_knowledge(tags=" in body, "a limit with no road across is a shrug"


def test_a_covered_title_is_warned_as_well_because_the_boundary_cuts_both_ways() -> None:
    """The input the first version of this got wrong, and the reason the file exists twice over.

    An English title is *representable* by the index, which is a different statement from *its
    duplicate check is complete*. A Russian entry on the same subject is exactly as invisible to
    it as the reverse — the measurement that started this returned 10 sources and 15 sources with
    an intersection of zero, and zero has two sides.

    A version warning only the unrepresented author reads as "English writers are safe", which is
    the false half of a true fact, delivered to the writer at the moment they decide whether a
    duplicate exists.
    """
    lines = _similarity_blind_spot(_LATIN)

    assert lines, "an English title's duplicate check is just as blind to the other script"
    body = lines[0]
    assert "not impossible" in body, (
        "the sentence must describe the mechanism the project measured — a crossing that "
        "ranks far down, not an index that cannot represent the script at all"
    )
    assert "would rank too low to appear here" in body
    assert "This entry is written in latin script" not in body, (
        "the general branch must not accuse a covered title of being unrepresented — the two "
        "sentences differ because the situations differ"
    )


def test_the_sharper_sentence_is_reserved_for_the_unrepresented_author() -> None:
    """Two branches, and they have to be distinguishable or one of them is decoration."""
    unrepresented = _similarity_blind_spot(_CYRILLIC)[0]
    covered = _similarity_blind_spot(_LATIN)[0]

    assert "written in cyrillic script" in unrepresented
    assert 'script="cyrillic"' in unrepresented
    assert unrepresented != covered


def test_silence_belongs_only_to_a_multilingual_model_that_represents_the_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proof the caution CAN fall silent — otherwise "it always speaks" is untested by anything.

    On a monolingual model no title reaches the silent branch and no assertion over real inputs
    can exercise it. Swapping the registry answer is the only input that can, and without it the
    guard is a line nobody has ever seen do its job — deleted by the next reader as dead weight,
    correctly, on every piece of evidence available to them.
    """
    multilingual = replace(
        model_for(KNOWLEDGE_COLLECTION), scripts=frozenset({"latin", "cyrillic"}),
    )
    monkeypatch.setattr(knowledge_tool, "model_for", lambda _collection: multilingual)

    assert _similarity_blind_spot(_CYRILLIC) == [], (
        "with an index that represents both scripts there is no boundary to declare, and the "
        "caution must go quiet rather than warn about a limit that no longer exists"
    )


def test_a_multilingual_model_still_declares_a_script_it_was_not_trained_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect 77534ec1: "covers every script" meant Latin and Cyrillic, so a Greek entry on a
    Latin-and-Cyrillic index was called covered. Coverage is now per script, from the card."""
    multilingual = replace(
        model_for(KNOWLEDGE_COLLECTION), scripts=frozenset({"latin", "cyrillic"}),
    )
    monkeypatch.setattr(knowledge_tool, "model_for", lambda _collection: multilingual)

    caution = _similarity_blind_spot(_GREEK)

    assert caution, "an entry in a script the index was not trained on was declared covered"
    assert "written in greek script" in caution[0]


@pytest.mark.parametrize(
    "text",
    [_CYRILLIC, _LATIN, _CYRILLIC_WITH_IDENTIFIERS, _MIXED, _NO_LETTERS, "", _GREEK],
)
def test_both_wrappers_of_one_search_reach_the_same_verdict(text: str) -> None:
    """Derived from the SIBLING, not from a list of expected answers.

    `ask_question` and `store_knowledge` run one index. If their rules drift, the same entry
    gets a caution on one surface and none on the other, and a reader learns that the caution
    is unreliable — which costs more than the caution buys.

    Asserting agreement rather than a fixed verdict is deliberate: when the model registry gains
    a multilingual model, BOTH sides fall silent together and this test keeps passing without
    anyone remembering to update a fixture.
    """
    speaks_on_search = bool(language_limit_note(text))
    speaks_on_write = bool(_similarity_blind_spot(text))

    assert speaks_on_search == speaks_on_write, (
        f"one wrapper of the knowledge index warns about {text!r} and the other does not — "
        f"ask_question: {speaks_on_search}, store_knowledge: {speaks_on_write}"
    )


def test_the_facts_come_from_the_registry_and_not_from_this_prose() -> None:
    """A model swap must not leave either sentence describing the model it replaced.

    Both surfaces name the model and the scripts it covers; both read them from
    `model_for(KNOWLEDGE_COLLECTION)`. This asserts the rendered text actually carries what the
    registry says, so a hard-coded `bge-small-en-v1.5` in either sentence goes red on the day
    the registry changes — the day nobody is looking at these two files.
    """
    model = model_for(KNOWLEDGE_COLLECTION)
    if not model.represents_one_script:
        pytest.skip("the shipped model is multilingual; a Cyrillic entry crosses no boundary")

    body = _similarity_blind_spot(_CYRILLIC)[0]

    assert model.name in body, "the sentence names a model the registry does not"
    for script in model.scripts:
        assert script in body, f"the registry covers {script} and the sentence does not say so"


class _StubClient:
    """A gateway that finds nothing similar — the state that reads as "no duplicate exists"."""

    def __init__(self, results: list[dict[str, object]] | None = None) -> None:
        self._results = results or []

    async def find_similar_knowledge(self, *_a: object, **_k: object) -> dict[str, object]:
        return {"results": self._results}


@pytest.mark.parametrize("similar", [[], [{"fqn": "p::knowledge/note/o", "title": "t",
                                          "type": "note", "score": 0.7}]])
async def test_the_caution_reaches_the_rendered_answer(similar: list[dict[str, object]]) -> None:
    """The whole point, and the assertion that was missing until a mutation exposed it.

    Deleting the call to `_similarity_blind_spot` from `_render_stored` left 1141 tests green:
    every other test here drives the helper directly, so a perfect helper that nobody calls
    passes all of them. A signal that does not reach the reader is the defect this change exists
    to remove, reproduced one level down in its own test file.

    Both parametrisations matter. The EMPTY one is the input the fix is for — an empty list is
    what reads as "nothing like this exists" — and it is also the one a renderer that hangs the
    caution inside `if similar_entries:` would silently fail.
    """
    rendered = await _render_stored(
        cast("Any", _StubClient(similar)),
        "proj",
        {"fqn": "p::knowledge/note/x", "linked_count": 2},
        title=_LATIN,
        content="body text " * 40,
        entry_type="note",
        patterns=["docs/"],
        resolution=AnchorResolution(anchors=[]),
    )

    assert "<similarity_blind_spot" in rendered, (
        f"the duplicate check rendered {len(similar)} similar entries and never said what it "
        f"could not have seen — an author reads that as a complete answer"
    )
    assert "</knowledge_stored>" in rendered, "and it must stay inside the report"


async def test_the_caution_judges_the_very_text_the_search_was_given() -> None:
    """A fact about the title, printed where a fact about the check is owed.

    The search embeds `title | content[:300]`. The caution used to run on the title alone, so an
    English title over a Russian body was announced as `script="latin"` — true of the title, and
    not what the reader is reading it for: the query that actually went to the index was
    bilingual.

    Both now go through `duplicate_check.similarity_query_text`, one expression with two consumers, which is why
    this asserts against that function rather than against a copy of its format string. A test
    holding its own copy of the format is a second definition, and the pair drifts exactly the way
    the caution and the search just did.
    """
    latin_title = "Release gate leg 16b"
    cyrillic_body = "Проверка кириллического тела записи, " * 6

    from_the_search_text = _similarity_blind_spot(
        similarity_query_text(latin_title, cyrillic_body),
    )
    from_the_title_alone = _similarity_blind_spot(latin_title)

    assert from_the_search_text != from_the_title_alone, (
        "judging the title alone and judging what the search was given produced the same "
        "sentence, so this input cannot tell the two apart — pick one where they differ"
    )
    assert 'script="latin"' in from_the_title_alone[0]
    assert 'script="latin"' not in from_the_search_text[0], (
        "the caution announced the TITLE's script while the query the index actually received "
        "was bilingual — the attribute is read as a fact about the check"
    )


async def test_the_rendered_report_uses_that_same_text_too() -> None:
    """And the wiring, because the helper being right proves nothing about the call site."""
    rendered = await _render_stored(
        cast("Any", _StubClient([])),
        "proj",
        {"fqn": "p::knowledge/note/x", "linked_count": 1},
        title="Release gate leg 16b",
        content="Проверка кириллического тела записи, " * 6,
        entry_type="note",
        patterns=["docs/"],
        resolution=AnchorResolution(anchors=[]),
    )

    assert 'script="latin"' not in rendered, (
        "the report judged the title while the search judged title-plus-body"
    )
    assert "<similarity_blind_spot" in rendered


def test_the_shipped_knowledge_index_crosses_the_boundary_and_both_surfaces_fall_silent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KC-2.26: the knowledge collection is registered on `multilingual-e5-large`, which represents
    both scripts (ru→en median rank 12 against 341 on bge-small, AF-273). On the registry as
    shipped there is no boundary to declare, and neither wrapper may claim one."""
    monkeypatch.setitem(
        embedding_model._MODEL_BY_COLLECTION, KNOWLEDGE_COLLECTION, _SHIPPED_KNOWLEDGE_MODEL,  # noqa: SLF001
    )

    assert not _SHIPPED_KNOWLEDGE_MODEL.represents_one_script
    assert _SHIPPED_KNOWLEDGE_MODEL.represents("cyrillic")
    assert _SHIPPED_KNOWLEDGE_MODEL.represents("latin")
    for text in (_CYRILLIC, _LATIN):
        assert _similarity_blind_spot(text) == []
        assert language_limit_note(text) == ""
