"""What `list_knowledge` says about the titles a `name_match` could not reach because of its alphabets.

graph-service counts them and how many of them carry a tag in the query's alphabets
(`titles_out_of_script`, AF-342, defect 77534ec1); this module renders that for the listing, with the
alphabets named from the answer — any Unicode script, never "the other one".
"""

from __future__ import annotations

from typing import Any, cast

from ai_council_shared.text_script import script_label

from mcp_server.xml_text import xml_attr, xml_text


def out_of_script_count(data: dict[str, Any]) -> int:
    """How many live titles carry no letter of the query's alphabets; 0 when not reported."""
    return _out_of_script_block(data)[0]


def _out_of_script_block(data: dict[str, Any]) -> tuple[int, list[str]]:
    """The count of titles this query's alphabets cannot reach, and those alphabets."""
    block = data.get("titles_out_of_script")
    if not isinstance(block, dict):
        return 0, []
    scripts = block.get("query_scripts")
    named = [str(s) for s in scripts if s] if isinstance(scripts, list) else []
    return int(cast("Any", block.get("count") or 0)), named


def _out_of_script_tagged(data: dict[str, Any]) -> tuple[int, int] | None:
    """(entries with any tag, entries with a tag in the query's alphabets); None when not reported."""
    block = data.get("titles_out_of_script")
    if not isinstance(block, dict) or block.get("tagged") is None:
        return None
    block = cast("dict[str, Any]", block)
    return int(block.get("tagged") or 0), int(block.get("tagged_in_query_scripts") or 0)


def _letters_of(scripts: list[str]) -> str:
    """`Latin letters`, `Latin or Cyrillic letters` — named from the data, never from a list here."""
    return " or ".join(xml_text(script_label(s)) for s in scripts) + " letters"


def _tag_road(count: int, tagged: tuple[int, int] | None, letters: str) -> str:
    """Whether `tags=` reaches that region, as graph-service measured it — never as a constant.

    A tag is found whole in any alphabet, so what decides the road is whether the entries carry
    tags at all; how many carry one in the reader's own letters is said beside it, not assumed to
    be the only tag a reader can type. Unreported (a graph-service from before the count) says
    nothing: a road nobody measured is the claim defect 77534ec1 was about.
    """
    if tagged is None:
        return ""
    any_tag, in_letters = tagged
    them = "it" if count == 1 else "them"
    if any_tag == 0:
        return f" None of {them} carries a tag, so list_knowledge(tags=...) does not reach {them} either."
    carriers = (
        ("It carries" if count == 1 else "Every one of them carries") + " tags"
        if any_tag >= count else f"{any_tag} of them carry tags"
    )
    return (
        f" {carriers}, and list_knowledge(tags=...) finds an entry by any tag it carries, in any "
        f"alphabet; {in_letters} of {them if any_tag >= count else 'those'} carry one in {letters}."
    )


def out_of_script_hint(data: dict[str, Any]) -> str:
    """Rendered on EVERY page, not only the empty one — which is the whole reason it exists.

    `name_match` reads titles and nothing else. A query written in some alphabets therefore
    cannot reach a title written without a single letter of them, no matter how it is reworded,
    and the miss leaves no trace: rows come back, and rows read as an answer.

    Measured on the session that added this. `name_match="green coincidence"` returned a page;
    the entry actually wanted was `knowledge/note/1c3159abc28c4e38817bcf0cd6102bdd`, titled in
    Cyrillic, live, seven entities linked,
    every one of its tags English. The searcher concluded the base knew nothing and was one
    step from writing a duplicate beside it — the outcome this listing's own comments record
    five agents reaching after an empty answer.

    Zero renders nothing, and that silence is a statement: your alphabets reach every title
    here. It is not "no data" — the count is computed on every listing that carries a filter.

    The roads across are stated only as far as they are true: a `name_match` in the titles' own
    alphabet always reaches them; `tags=` as far as graph-service counted tags on them
    (`_tag_road`). The alphabets are named from the answer — there is no "other alphabet"
    on a base that holds more than two.
    """
    count, scripts = _out_of_script_block(data)
    if not count or not scripts:
        return ""
    one = count == 1
    letters = _letters_of(scripts)
    tagged = _out_of_script_tagged(data)
    tagged_attr = (
        "" if tagged is None
        else f' tagged="{xml_attr(tagged[0])}" tagged_in_query_scripts="{xml_attr(tagged[1])}"'
    )
    return (
        f'\n  <out_of_script count="{xml_attr(count)}" query_scripts="{xml_attr(" ".join(scripts))}"'
        f"{tagged_attr}>"
        f'{count} live {"entry carries a title" if one else "entries carry titles"} with no '
        f"{letters.removesuffix(' letters')} letter at all — work titled in other alphabets that NO "
        f"`name_match` in {letters} can reach, because the filter reads titles. This is not a "
        f'claim that {"it is" if one else "they are"} what you wanted; it is the region of the '
        f"base your query could not see. A `name_match` written in "
        f'{"its" if one else "their"} own alphabet reaches {"it" if one else "them"}.'
        f"{_tag_road(count, tagged, letters)}</out_of_script>"
    )
