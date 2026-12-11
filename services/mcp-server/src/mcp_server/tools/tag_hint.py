"""What `list_knowledge` says about the tags it was asked to filter by.

graph-service reports the unmatched tags with their near misses and the project's commonest
tags (`tags_unmatched`, ADR-133), and how many entries carry each `tags_all` tag apart when their
intersection is empty (`tags_all_apart`, ADR-234); this module renders both for the listing.
"""

from __future__ import annotations

from typing import Any, cast

from ai_council_shared.text_script import script_label

from mcp_server.xml_text import xml_text


def tags_unmatched(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The requested tags no live entry carries, as the server reported them."""
    block = data.get("tags_unmatched")
    if not isinstance(block, dict):
        return []
    return [u for u in (block.get("tags") or []) if isinstance(u, dict) and u.get("tag")]


def _named_tags(items: object) -> str:
    return ", ".join(
        f"{xml_text(str(t.get('tag')))} ({xml_text(str(t.get('entries')))})"
        for t in (items if isinstance(items, list) else [])
        if isinstance(t, dict) and t.get("tag")
    )


def _near_miss_sentence(asked: str, near: object) -> str:
    """One unmatched tag and its near misses, each named by which way the containment runs.

    graph-service reports `near` in BOTH directions — tags that contain what was asked
    (`agentmemory` → `agentmemory-audit`) and tags that stand inside it (`english,` →
    `english`). One phrase for both told the second reader the base was at fault when it was
    their own spelling.
    """
    low = asked.lower()
    items = [t for t in (near if isinstance(near, list) else []) if isinstance(t, dict)]
    inside = [t for t in items if str(t.get("tag", "")).lower() in low]
    around = [t for t in items if t not in inside]
    tag = xml_text(asked)
    if not inside and not around:
        return f"No live entry carries the tag `{tag}`."
    said = [f"`{tag}` is not a tag here."]
    if inside:
        said.append(f"These tags stand inside what you wrote: {_named_tags(inside)}.")
    if around:
        said.append(f"These tags contain it: {_named_tags(around)}.")
    return " ".join(said)


def tags_unmatched_hint(data: dict[str, Any], *, page_has_rows: bool) -> str:
    """Rendered on EVERY page — for the same reason `_out_of_script_hint` is.

    `tags` is ANY-of: with `tags="<a Cyrillic word>,measured"` the page is full of `measured` entries, and a
    reader holding rows believes every tag matched. So on a full page this line says whose rows
    they are, and on an empty one it says why there are none — production 2026-09-22, an agent
    filtered by a Cyrillic tag in a project whose tags are all Latin, and the answer was four
    words. The tags that DO exist are named, never counted: a count sends the reader to invent
    the tag, and the tag they invent is the one they typed.
    """
    unmatched = tags_unmatched(data)
    if not unmatched:
        return ""
    block = cast("dict[str, Any]", data.get("tags_unmatched"))
    parts: list[str] = []
    for item in unmatched:
        parts.append(_near_miss_sentence(str(item["tag"]), item.get("near")))
    scripts = [s for s in (block.get("scripts_absent") or []) if isinstance(s, str) and s]
    if scripts:
        alphabets = " or ".join(xml_text(script_label(s)) for s in scripts)
        parts.append(
            f"No tag in this project is written in {alphabets} letters, so no rewording in that "
            "alphabet can match.",
        )
    common = _named_tags(block.get("common"))
    if common:
        parts.append(f"The commonest tags here: {common}.")
    lead = (
        "The rows in this listing came from the OTHER tags you asked for — the filter matches "
        "ANY of them. "
        if page_has_rows else ""
    )
    return (
        f'\n  <tags_unmatched count="{len(unmatched)}">{lead}The tag filter compares whole tags, '
        "exactly as written. " + " ".join(parts) + "</tags_unmatched>"
    )


def tags_all_apart_hint(data: dict[str, Any]) -> str:
    """An empty `tags_all` page: how many entries carry each tag on its own (ADR-234, decision 9).

    Without it "no entry carries one of these" and "each is carried, never together" read the same, and only the
    second is an answer about the intersection.
    """
    apart = [t for t in (data.get("tags_all_apart") or []) if isinstance(t, dict) and t.get("tag")]
    if not apart:
        return ""
    return (
        f'\n  <tags_all_apart count="{len(apart)}">No entry carries all of these tags together. '
        f"Entries carrying each one apart: {_named_tags(apart)}.</tags_all_apart>"
    )


def tag_filter_hints(data: dict[str, Any], *, page_has_rows: bool) -> str:
    """Everything the listing says about its tag filters, in reading order: tags nobody carries, then an empty
    intersection's tags apart."""
    return tags_unmatched_hint(data, page_has_rows=page_has_rows) + tags_all_apart_hint(data)
