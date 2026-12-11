"""The knowledge listing reads, of each entry, the text the reader's line sees (ADR-233 BR-D5; BR-4.4c).

Every part of the listing that reads an entry's text reads the one ``revision_select`` chooses for the reader's line:
the page's columns (title, tags, hash, citation), the title search, the tag filter, the order by title, the draft's
stamp, the count and the type facets beside the page, the narrow read of titles (``list_knowledge_titles``), and the
entries an empty page hands over by tag. A text its line deleted is not listed, except to a reader asking for the
deleted, who gets it as deleted on that line.

The texts are written by the product's edit (``update_knowledge`` and the deletion's revision on the writer's line,
) over a real git history swept and settled by
the sweep's own passes. Each case stands on an input where the head answers differently, with ``main``'s reader — who
gets the head — as its control, and a listing with no line as the control of the parameters.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.knowledge.entries import update_knowledge
from graph_service.domain.knowledge.listing import ListingAsk, list_knowledge, list_knowledge_titles
from graph_service.domain.knowledge.provenance_links import record_knowledge_provenance
from graph_service.domain.knowledge.reads import get_knowledge
from graph_service.domain.provenance import Citation

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    AUTHOR,
    PID,
    REPO,
    _delete_on,
    _hash,
    _main_with_an_entry,
    _World,
    _write,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

_HEAD_TITLE = "the entry"
_X_TITLE = "aardvark notes, as x calls them"
_X_TAG = "only-on-x"


def _line(branch: str) -> visibility.ReaderLine:
    return visibility.ReaderLine(branch=branch, repo_id=REPO)


async def _list(graph: Neo4jRepository, branch: str | None, **ask: Any) -> dict[str, Any]:  # noqa: ANN401 — list_knowledge's own keywords
    if branch is None:
        return await list_knowledge(graph, PID, caller_user_id=AUTHOR, **ask)
    return await list_knowledge(
        graph, PID, caller_user_id=AUTHOR, line=_line(branch), apply_branch_scope=True, **ask,
    )


def _rows(listed: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(row["fqn"]): row for row in listed["entries"]}


async def _x_edits(graph: Neo4jRepository, entry: str) -> dict[str, Any]:
    """``x`` retitles the entry, rewrites its body and tags it — one revision of ``x``."""
    seen = await get_knowledge(graph, PID, entry, AUTHOR, line=_line("x"))
    edited = await update_knowledge(
        graph, PID, entry, title=_X_TITLE, content="the body as x has it", tags=[_X_TAG], author_ids=[AUTHOR],
        expected_content_hash=str(seen["content_hash"]),
        writer=visibility.WriterLine(branch="x", repo_id=REPO),
    )
    assert isinstance(edited, dict) and "error" not in edited and edited.get("revision"), edited
    return edited


async def _edited_on_x(tmp_path: Path, graph: Neo4jRepository) -> tuple[_World, str, dict[str, Any]]:
    world, entry = await _main_with_an_entry(tmp_path, graph)
    await world.cut("x")
    edited = await _x_edits(graph, entry)
    await world.settle()
    return world, entry, edited


class TestThePage:
    async def test_carries_the_title_tags_and_hash_of_its_line(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        _world, entry, edited = await _edited_on_x(tmp_path, graph)

        on_x, on_main = _rows(await _list(graph, "x"))[entry], _rows(await _list(graph, "main"))[entry]

        assert (on_x["title"], on_x["tags"], on_x["content_hash"]) == (_X_TITLE, [_X_TAG], edited["content_hash"])
        head = await _hash(graph, entry)
        assert (on_main["title"], on_main["tags"], on_main["content_hash"]) == (_HEAD_TITLE, [], head)

    async def test_a_listing_with_no_line_reads_the_head(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The control of the parameters: a scope that narrows nothing is sent the choice's parameters and gets the
        head."""
        _world, entry, _edited = await _edited_on_x(tmp_path, graph)

        assert _rows(await _list(graph, None))[entry]["title"] == _HEAD_TITLE

    async def test_carries_the_citation_of_its_line_s_text(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """BR-4.3c-2b-3: a citation belongs to the text it cites — the head cites nothing here."""
        world, entry, edited = await _edited_on_x(tmp_path, graph)
        cited = await record_knowledge_provenance(
            graph, PID, str(edited["revision"]), citation=Citation(paths=["src/app.py"]),
        )
        assert "error" not in cited, cited
        await world.settle()

        assert _rows(await _list(graph, "x"))[entry]["cited_files"] == ["src/app.py"]
        assert _rows(await _list(graph, "main"))[entry]["cited_files"] == []


class TestTheFilters:
    async def test_the_title_search_reads_the_line_s_title(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        _world, entry, _edited = await _edited_on_x(tmp_path, graph)

        on_x = await _list(graph, "x", name_match="aardvark")
        on_main = await _list(graph, "main", name_match="aardvark")

        assert (list(_rows(on_x)), on_x["total"]) == ([entry], 1)
        assert (list(_rows(on_main)), on_main["total"]) == ([], 0)

    async def test_the_tag_filter_reads_the_line_s_tags(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        _world, entry, _edited = await _edited_on_x(tmp_path, graph)

        on_x, on_main = await _list(graph, "x", tags=[_X_TAG]), await _list(graph, "main", tags=[_X_TAG])

        assert (list(_rows(on_x)), on_x["by_type"].get("note")) == ([entry], 1)
        assert list(_rows(on_main)) == []

    async def test_the_order_by_title_reads_the_line_s_title(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        middle = await _write(graph, "middle", "a neighbour")
        await world.settle()
        await world.cut("x")
        await _x_edits(graph, entry)
        await world.settle()

        def order(listed: dict[str, Any]) -> list[str]:
            return [str(row["fqn"]) for row in listed["entries"]]

        assert order(await _list(graph, "x", sort_by="title", sort_desc=False)) == [entry, middle]
        assert order(await _list(graph, "main", sort_by="title", sort_desc=False)) == [middle, entry]

    async def test_a_draft_s_review_on_the_line_is_listed_there(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """A machine draft's stamp is its head's (BR-4.3c-2b-2): ``x``'s revision of it is no draft on ``x``. The stamp
        is PLANTED on the head after ``x``'s edit, as a draft reviewed from a branch keeps it."""
        _world, entry, _edited = await _edited_on_x(tmp_path, graph)
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.provisional_until = '2999-01-01T00:00:00+00:00'", fqn=entry,
        )

        assert entry in _rows(await _list(graph, "x"))
        assert entry not in _rows(await _list(graph, "main"))


class TestADeletionOnTheLine:
    async def test_is_not_listed_there_and_counts_as_deleted(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry, edited = await _edited_on_x(tmp_path, graph)
        await _delete_on(world, entry, "x", (str(edited["content_hash"]),))
        await world.settle()

        on_x = await _list(graph, "x", name_match="aardvark")
        with_deleted = _rows(await _list(graph, "x", include_deleted=True))

        assert (list(_rows(on_x)), on_x["deleted_matches"]) == ([], 1)
        assert with_deleted[entry]["deleted_at"], with_deleted[entry]
        assert entry in _rows(await _list(graph, "main"))


class TestTheTitlesRead:
    async def test_carries_the_title_and_hash_of_its_line(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        _world, entry, edited = await _edited_on_x(tmp_path, graph)

        async def titles(branch: str) -> dict[str, dict[str, Any]]:
            read = await list_knowledge_titles(
                graph, ListingAsk(project_id=PID, caller_user_id=AUTHOR, line=_line(branch), apply_branch_scope=True),
            )
            return {str(row["fqn"]): row for row in read["entries"]}

        assert ((await titles("x"))[entry]["title"], (await titles("x"))[entry]["content_hash"]) == (
            _X_TITLE, edited["content_hash"],
        )
        assert (await titles("main"))[entry]["title"] == _HEAD_TITLE


class TestTheEntriesAnEmptyPageHandsOver:
    async def test_are_only_those_the_reader_s_line_sees(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """An empty page hands over the entries carrying a tag the word lives in — never one of another branch's."""
        world, _entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        on_y = await _write(graph, "a note of y", "body", branch="y")
        on_main = await _write(graph, "a note of main", "body")
        await world.settle()
        await graph.query(
            "MATCH (k:KnowledgeEntry) WHERE k.fqn IN $fqns SET k.tags = '[\"zebra-notes\"]'", fqns=[on_y, on_main],
        )

        handed = await _list(graph, "main", name_match="zebra")

        assert [str(row["fqn"]) for row in handed["entries_by_tag"]] == [on_main], handed["entries_by_tag"]
