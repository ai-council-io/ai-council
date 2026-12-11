"""`name_match` reads titles, so an alphabet decides what a query can reach — and it must say so.

The listing filter matches on TITLE and nothing else. A query written in one alphabet therefore
cannot reach a title carrying no letter of that alphabet, no matter how it is reworded: the miss is
a property of the surface, not of the wording.

Measured on the session that added this, on itself:

    list_knowledge(name_match="green coincidence")   ->  a page of rows
    the entry actually wanted                            `Гейт, зелёный по совпадению`
                                                         live, 7 entities linked, tags all English

The searcher read the rows as an answer and concluded the base held nothing on the subject. Every
other signpost on this listing is armed for the EMPTY page, so none of them fired — and the full
page is the worse case: **zero rows read as a question, ten wrong rows read as a finished answer.**
That is the same defect AF-214 corrected for `out_of_scope`, one axis over.

So the check below is not "does the hint exist". It is: does the signal survive the producer, the
schema hop, and BOTH renderer branches — with the full page checked first, because that is the one
that was missing.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import pytest
from api_gateway.schemas.knowledge import KnowledgeListResponse
from graph_service.domain.knowledge.listing import _tag_pattern, _title_pattern, _titles_out_of_script
from mcp_server.tools.knowledge_tool import _format_knowledge_list

API_TYPES = Path(__file__).resolve().parents[3] / "ui" / "src" / "types" / "api.ts"


class _FakeRepo:
    """Answers the out-of-script census with fixed counts; records the patterns it was asked."""

    def __init__(self, unreachable: int, tagged: int = 0, in_letters: int = 0) -> None:
        self._unreachable = unreachable
        self._tagged = tagged
        self._in_letters = in_letters
        self.patterns: list[str] = []
        self.tag_patterns: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "NOT coalesce(k.title, '') =~ $pattern" in cypher:
            self.patterns.append(str(params.get("pattern")))
            self.tag_patterns.append(str(params.get("tag_pattern")))
            return [{
                "total": self._unreachable, "tagged": self._tagged,
                "tagged_in_query_scripts": self._in_letters,
            }]
        return []


def _page(extra: dict[str, Any], *, entries: int) -> dict[str, Any]:
    rows = [
        {
            "fqn": f"p::knowledge/note/{n}", "title": f"entry {n}", "type": "note",
            "tags": ["method"], "format": "markdown", "linked": 1,
        }
        for n in range(entries)
    ]
    return {"entries": rows, "total": entries, "has_more": False, **extra}


async def test_the_producer_reports_the_region_a_latin_query_cannot_address() -> None:
    repo = _FakeRepo(38, tagged=35, in_letters=30)

    result = await _titles_out_of_script(cast("Any", repo), "p", "green coincidence")

    assert result == {"titles_out_of_script": {
        "count": 38, "query_scripts": ["latin"], "tagged": 35, "tagged_in_query_scripts": 30,
    }}
    assert repo.patterns == [r"(?s).*[\p{Islatin}].*"], (
        "the census must ask for titles carrying no letter of the CALLER's script — asking for "
        "another script would count a Russian title quoting `grep_code` as unreachable when a "
        "Latin query reaches it perfectly well"
    )
    assert repo.tag_patterns == [_tag_pattern(frozenset({"latin"}))], (
        "the tag count must be taken in the caller's alphabet: a tag the reader can type"
    )


async def test_a_cyrillic_query_gets_the_mirror_answer() -> None:
    """The opposite input. A producer hard-coded to Latin passes the test above."""
    repo = _FakeRepo(7, tagged=7, in_letters=0)

    result = await _titles_out_of_script(cast("Any", repo), "p", "зелёный")

    assert result == {"titles_out_of_script": {
        "count": 7, "query_scripts": ["cyrillic"], "tagged": 7, "tagged_in_query_scripts": 0,
    }}
    assert repo.patterns == [r"(?s).*[\p{Iscyrillic}].*"]
    assert repo.tag_patterns == [_tag_pattern(frozenset({"cyrillic"}))]


@pytest.mark.parametrize(
    ("query", "scripts"),
    [
        ("grep_code отвечает", ["cyrillic", "latin"]),
        ("Αθήνα", ["greek"]),
        ("東京タワー", ["han", "katakana"]),
    ],
)
async def test_any_script_and_any_number_of_them_get_the_census(query: str, scripts: list[str]) -> None:
    """Defect 77534ec1: the census knew two scripts and fell silent when a query held both — on a
    base with a third alphabet a Latin-and-Cyrillic query cannot reach it, and a Greek or Japanese
    query got no census at all."""
    repo = _FakeRepo(3, tagged=1)

    result = await _titles_out_of_script(cast("Any", repo), "p", query)

    assert result["titles_out_of_script"]["query_scripts"] == scripts
    assert repo.patterns == [_title_pattern(frozenset(scripts))]


async def test_the_page_types_declare_exactly_what_the_producer_sends() -> None:
    """The Knowledge page typed this block `{total, script}` — keys graph-service never sent — and its
    test fed it the invented shape, so the note was green in vitest and never drawn on the page.

    Derived from the producer's own answer, not from a list here; `api.ts` is read as text, as
    `test_the_knowledge_page_declares_every_review_key_the_agent_reads.py` does.
    """
    produced = await _titles_out_of_script(cast("Any", _FakeRepo(38, tagged=1)), "p", "green")
    sent = set(produced["titles_out_of_script"])

    text = API_TYPES.read_text(encoding="utf-8")
    block = re.search(r"^  titles_out_of_script\?: \{\n(.*?)^  \}", text, re.MULTILINE | re.DOTALL)
    assert block, f"{API_TYPES} declares no `titles_out_of_script` block"
    declared = set(re.findall(r"^    (\w+)\??:", block.group(1), re.MULTILINE))

    assert declared == sent, (
        f"the page types {sorted(declared)} and graph-service sends {sorted(sent)}: a key typed "
        "and never sent reads as undefined on the page, a key sent and never typed is not drawn"
    )


@pytest.mark.parametrize(
    ("query", "why"),
    [
        ("2026-08-25", "a query with no letters says nothing about alphabet"),
        ("   ", "an absent filter has no reach to report on"),
    ],
)
async def test_the_census_is_silent_where_it_has_nothing_to_say(query: str, why: str) -> None:
    """Anti-vacuity from the other side: a signpost that always speaks is noise, not a signal."""
    repo = _FakeRepo(38)

    assert await _titles_out_of_script(cast("Any", repo), "p", query) == {}, why
    assert repo.patterns == [], "and it must not cost a round trip to stay silent"


async def test_zero_unreachable_titles_render_nothing_at_all() -> None:
    """Silence here MEANS something: your alphabet reaches every title in this project.

    Deliberately different from the convention's default that an empty signal still renders. That
    rule exists so "0 findings" cannot be confused with "never computed" — and here the count is
    computed on every filtered listing, so there is no third state to confuse it with. A line
    saying "0 titles are out of your reach" on every single search is the noise that gets the
    whole signpost skimmed past, including on the pages where it is not zero.
    """
    repo = _FakeRepo(0)

    assert await _titles_out_of_script(cast("Any", repo), "p", "green") == {}


async def test_the_signal_survives_the_gateway_hop() -> None:
    """Derived from the PRODUCER, not from a list of fields — the author who forgets a key when
    writing the schema forgets the same key when writing the list.

    `KnowledgeListResponse` is a FILTER: a key it does not name is dropped with no error and no
    failing test. This hop has eaten four keys in this repository already.
    """
    produced = await _titles_out_of_script(cast("Any", _FakeRepo(38)), "p", "green")

    declared = set(KnowledgeListResponse.model_fields)
    missing = sorted(set(produced) - declared)

    assert not missing, (
        "graph-service returns these keys and the gateway schema does not declare them, so they "
        "are dropped between the producer and the renderer that reads them: " + ", ".join(missing)
    )


async def test_a_full_page_says_what_the_query_could_not_address() -> None:
    """The branch that was missing, and the reason this file exists.

    A reader holding rows believes they are the answer. If the only place this is said is the
    empty page, the warning is absent exactly where the reader is most certain — and `total`
    goes on being read as the size of the base.
    """
    rendered = _format_knowledge_list(
        _page({"titles_out_of_script": {"count": 38, "query_scripts": ["latin"]}}, entries=3),
    )

    assert 'titles_out_of_script="38"' in rendered, (
        "the header must carry the count: a caller computing anything from `total` reads "
        "attributes, and prose is for humans"
    )
    assert "<out_of_script" in rendered, "and the body must say what the number means"
    assert "A `name_match` written in their own alphabet reaches them" in rendered, (
        "a diagnosis with no road across is the hint this base measured being ignored — and a "
        "title filter in the titles' own alphabet is the one road that always exists"
    )


def _hint(
    tagged: tuple[int, int] | None, *, count: int = 38, scripts: tuple[str, ...] = ("latin",),
) -> str:
    block: dict[str, Any] = {"count": count, "query_scripts": list(scripts)}
    if tagged is not None:
        block["tagged"], block["tagged_in_query_scripts"] = tagged
    rendered = _format_knowledge_list(_page({"titles_out_of_script": block}, entries=3))
    found = re.search(r"<out_of_script[^>]*>(.*?)</out_of_script>", rendered, re.DOTALL)
    assert found, rendered
    return found.group(0)


def test_the_tag_road_is_offered_when_every_one_carries_tags() -> None:
    hint = _hint((38, 38))

    assert 'tagged="38" tagged_in_query_scripts="38"' in hint
    assert "Every one of them carries tags" in hint
    assert "list_knowledge(tags=...) finds an entry by any tag it carries, in any alphabet" in hint
    assert "38 of them carry one in Latin letters" in hint


def test_a_partial_tag_road_says_how_far_it_reaches() -> None:
    hint = _hint((30, 12))

    assert "30 of them carry tags" in hint
    assert "12 of those carry one in Latin letters" in hint


def test_tags_in_another_alphabet_are_still_a_road() -> None:
    """The reading this replaced said a Cyrillic reader had no tag road when every unreachable
    entry carried a Latin tag — a reader is not limited to typing their query's alphabet."""
    hint = _hint((7, 0), count=7, scripts=("cyrillic",))

    assert "Every one of them carries tags" in hint
    assert "0 of them carry one in Cyrillic letters" in hint
    assert "does not reach" not in hint


def test_no_tag_road_is_offered_where_none_was_counted() -> None:
    """Defect 77534ec1: the hint recommended `tags=` as a constant — "Tags are English on both
    sides of that line" — on every base, including one where the tag filter reaches nothing."""
    hint = _hint((0, 0), count=7, scripts=("cyrillic",))

    assert "None of them carries a tag" in hint
    assert "does not reach them either" in hint
    assert "A `name_match` written in their own alphabet reaches them" in hint
    assert "English on both sides" not in hint


def test_an_unmeasured_tag_road_is_not_claimed() -> None:
    """A graph-service from before the count sends no `tagged`: say nothing about tags."""
    hint = _hint(None)

    assert "tagged=" not in hint
    assert "tags=" not in hint
    assert "A `name_match` written in their own alphabet reaches them" in hint


async def test_an_empty_page_says_it_too() -> None:
    """The other branch. Both, or the signal is only half delivered."""
    rendered = _format_knowledge_list(
        _page({"titles_out_of_script": {"count": 38, "query_scripts": ["latin"]}}, entries=0),
    )

    assert "<out_of_script" in rendered
    assert "38" in rendered


async def test_a_page_with_nothing_to_report_stays_quiet_in_both_branches() -> None:
    """The input on which a renderer that always prints answers wrongly."""
    for count in (0, 3):
        rendered = _format_knowledge_list(_page({}, entries=count))

        assert "out_of_script" not in rendered, (
            f"rendered the signpost with no signal behind it (entries={count})"
        )


def test_every_alphabet_of_the_query_is_named_and_no_other_one_is_invented() -> None:
    """There is no "other alphabet" on a base holding three; the hint names what the query used."""
    hint = _hint((2, 1), count=2, scripts=("cyrillic", "latin"))

    assert 'query_scripts="cyrillic latin"' in hint
    assert "with no Cyrillic or Latin letter at all" in hint
    assert "1 of them carry one in Cyrillic or Latin letters" in hint
