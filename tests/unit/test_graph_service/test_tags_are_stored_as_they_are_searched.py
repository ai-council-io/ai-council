"""An entry's tags are stored in the form readers search for — or a tag that exists cannot be found.

Measured 2026-09-23 on the local stand, with a known-answer row: entry `955e74fb…` carries the tag
`ПОЧИНЕНО`, every reader prints it, and

    list_knowledge(tags="ПОЧИНЕНО", all_branches=true)   ->  "No matching entries."

The tags live on the node as ONE JSON string, and the listing's tag filter looks for the JSON-quoted
tag inside it. The writers used `json.dumps` with its default `ensure_ascii=True`, so the node held
`"\\u041f\\u041e\\u0427…"` while the filter looked for `"ПОЧИНЕНО"`: every tag outside ASCII was
unreachable by the one filter that is supposed to cross the alphabet boundary. 17 of 3 426 live
entries on the stand; the production report that led here (`tags="ретро,…"`) is the same surface.

`former_titles` — the other JSON property a filter reads as text — was written with
`ensure_ascii=False` from the start, for exactly this reason. Tags now are too, legacy rows are
rewritten once by `normalise_stored_tags`, and an exact tag match asks for BOTH forms so its answer
does not depend on whether that pass has run yet.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.knowledge import rows as knowledge_rows
from graph_service.domain.knowledge.entries import update_knowledge
from graph_service.domain.knowledge.listing import list_knowledge
from graph_service.domain.knowledge.merge import merge_knowledge
from graph_service.domain.knowledge.node_props import _build_knowledge_props
from graph_service.domain.knowledge.rows import normalise_stored_tags, tag_needles

PID = "proj-1"
CYRILLIC = "ПОЧИНЕНО"
ESCAPED = json.dumps(CYRILLIC)  # the legacy form: "ПО…"


def _raw(stored: str) -> bool:
    """The stored string carries the tag as typed, and no escape of it."""
    return f'"{CYRILLIC}"' in stored and "\\u" not in stored


def test_a_new_entry_stores_a_non_ascii_tag_as_typed() -> None:
    props = _build_knowledge_props(
        "note", "t", "c", "markdown", [CYRILLIC, "measured"], [], PID, "2026-09-23T00:00:00Z",
    )

    assert _raw(props["tags"]), props["tags"]
    assert json.loads(props["tags"]) == [CYRILLIC, "measured"], "and it is still the same JSON"


@pytest.mark.asyncio
async def test_an_edit_stores_it_as_typed() -> None:
    stored = {
        "type": "note", "title": "t", "content": "c", "format": "markdown",
        "tags": json.dumps(["old"]), "affected_patterns": json.dumps([]),
        "author_ids": json.dumps([]), "deleted_at": None,
    }
    repo = AsyncMock()
    repo.query.side_effect = [[stored], [{"fqn": "f", "type": "note", "title": "t"}], [{"linked": 0}]]

    await update_knowledge(repo, PID, "f", tags=[CYRILLIC])

    written = [c.kwargs["tags"] for c in repo.query.await_args_list if "tags" in c.kwargs]
    assert written and _raw(written[0]), written


@pytest.mark.asyncio
async def test_a_merge_stores_the_union_as_typed() -> None:
    body = {
        "type": "note", "title": "t", "content": "c", "format": "markdown",
        "affected_patterns": json.dumps([]), "author_ids": json.dumps([]), "deleted_at": None,
    }
    target, source = f"{PID}::knowledge/note/t", f"{PID}::knowledge/note/s"
    rows = {
        target: [{**body, "tags": json.dumps(["measured"])}],
        source: [{**body, "tags": ESCAPED.join(["[", "]"])}],  # a legacy row
    }

    async def dispatch(cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "RETURN k.fqn AS fqn, k.type AS type" in cypher:
            return rows.get(str(params.get("fqn")), [])
        return []

    repo = AsyncMock()
    repo.query.side_effect = dispatch

    await merge_knowledge(repo, PID, target, [source], merged_content="merged")

    written = [c.kwargs["tags"] for c in repo.query.await_args_list if "tags" in c.kwargs]
    assert written and _raw(written[0]), written


def test_an_exact_match_asks_for_both_stored_forms() -> None:
    """Until the normalising pass has run, a legacy row holds the escaped form; after it, the raw
    one. A filter asking for one form answers for half the base during that window."""
    assert tag_needles([CYRILLIC]) == [f'"{CYRILLIC}"', ESCAPED]
    assert tag_needles(["measured"]) == ['"measured"'], "an ASCII tag has one form, asked once"
    assert tag_needles(['say "hi"']) == ['"say \\"hi\\""'], (
        "a quote inside a tag is escaped in storage, so the needle must be too — the old "
        "`'\"' + tag + '\"'` could never match it"
    )


@pytest.mark.asyncio
async def test_the_listing_filter_is_built_from_those_needles() -> None:
    repo = AsyncMock()
    repo.query.return_value = []

    await list_knowledge(repo, PID, tags=[CYRILLIC], limit=10)

    page = next(c for c in repo.query.await_args_list if "ORDER BY k.updated_at DESC" in c.args[0])
    assert page.kwargs.get("tag_needles") == tag_needles([CYRILLIC]), page.kwargs
    assert "$tag_needles" in page.args[0]


@pytest.mark.asyncio
async def test_the_normalising_pass_rewrites_legacy_rows_once() -> None:
    legacy = {"fqn": "a", "project_id": PID, "tags": json.dumps([CYRILLIC, "measured"])}
    already = {"fqn": "b", "project_id": PID, "tags": json.dumps(["measured"])}
    written: list[dict[str, Any]] = []

    async def dispatch(cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher == knowledge_rows.LEGACY_TAGS_CYPHER:
            return [legacy, already]
        if cypher == knowledge_rows.NORMALISE_TAGS_CYPHER:
            written.extend(params["rows"])
            return [{"normalised": len(params["rows"])}]
        return []

    repo = AsyncMock()
    repo.query.side_effect = dispatch

    assert await normalise_stored_tags(repo) == 1
    assert written == [{"fqn": "a", "project_id": PID, "tags": json.dumps([CYRILLIC, "measured"], ensure_ascii=False)}]
    assert "updated_at" not in knowledge_rows.NORMALISE_TAGS_CYPHER, (
        "a change of spelling is not an edit: the listing orders by updated_at, and a pass that "
        "touched it would reorder the base on every deploy"
    )
