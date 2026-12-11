"""A merge of entries made from a line the entries are not on stays on that line (ADR-233 BR-D3, BR-D4; BR-4.3c-2b).

The road under test is the product's own: ``knowledge.merge.merge_knowledge`` with the writer's line. What each line
then reads is the one choice every reader makes (``revision_select``, spliced as the BR-4.2 test splices it), over a
real git history swept and settled by the sweep's own passes. A merge writes revisions.

Each case is on an input where a merge into the head answers differently:

- a merge from a branch gives the branch the merged text and retires the sources there only (into the head, ``main``
  would read the merged text and lose the sources);
- the caller's ``expected_content_hash`` is compared with the text the branch sees, not with the head;
- the tags of a source are the ones the branch sees;
- a source the branch has deleted is refused, as a target deleted there is;
- a merge on the entries' own line changes the head and keeps its text before for a branch cut before it;
- the size of the body a store by title replaced is the size of the text the writer saw.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from graph_service.domain import visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.lifecycle import delete_knowledge
from graph_service.domain.knowledge.merge import merge_knowledge
from graph_service.domain.knowledge.rows import _parse_tags
from graph_service.domain.knowledge.write_scope import SeenFrom

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    _ORIGINAL,
    AUTHOR,
    PID,
    REPO,
    _content,
    _hash,
    _main_with_an_entry,
    _read,
    _write,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

_SOURCE = "the source's own text"
_MERGED = "the merged text"


def _from(branch: str) -> visibility.WriterLine:
    return visibility.WriterLine(branch=branch, repo_id=REPO)


async def _merge(graph: Neo4jRepository, target: str, source: str, branch: str, **asked: object) -> dict:
    return await merge_knowledge(
        graph, PID, target, [source], _MERGED, author_ids=[AUTHOR], writer=_from(branch), **asked,  # type: ignore[arg-type]
    )


async def _head(graph: Neo4jRepository, entry: str) -> dict:
    rows = await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.content AS content, k.deleted_at AS deleted_at, "
        "k.merged_into AS merged_into, k.tags AS tags",
        fqn=entry,
    )
    return dict(rows[0])


async def _revisions(graph: Neo4jRepository, entry: str) -> list[dict]:
    rows = await graph.query(
        "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) "
        "RETURN r.content AS content, r.content_hash AS hash, r.tombstone AS tombstone, r.tags AS tags, "
        "r.based_on AS based_on, r.merged_into AS merged_into, [(r)-[:ANCHORED_IN]->(b:Branch) | b.name] AS lines "
        "ORDER BY r.revision",
        fqn=entry,
    )
    return [dict(row) for row in rows]


async def _two_entries_on_main(tmp_path: Path, graph: Neo4jRepository) -> tuple[reader_world._World, str, str]:
    world, target = await _main_with_an_entry(tmp_path, graph)
    source = await _write(graph, "the source", _SOURCE)
    await world.settle()
    return world, target, source


class TestAMergeFromABranch:
    async def test_gives_the_branch_the_merged_text_and_retires_the_source_there_only(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, target, source = await _two_entries_on_main(tmp_path, graph)
        seen = await _hash(graph, target)
        await world.cut("x")

        result = await _merge(graph, target, source, "x")
        await world.settle()

        assert "error" not in result and str(result.get("revision", "")).startswith(f"{target}@"), result
        assert result.get("deleted_count") == 1, result
        assert await _content(graph, target, "x") == _MERGED
        assert await _content(graph, source, "x") is None, "the branch retired the source"
        assert await _content(graph, target, "main") == _ORIGINAL, "main was not merged"
        assert await _content(graph, source, "main") == _SOURCE, "main keeps the source"
        assert (await _head(graph, target))["content"] == _ORIGINAL
        assert (await _head(graph, source))["deleted_at"] is None
        written = (await _revisions(graph, target))[-1]
        assert (written["lines"], json.loads(written["based_on"])) == (["x"], [seen])
        assert written["hash"] == result.get("content_hash"), "the receipt names the hash the branch's text has"
        tomb = (await _revisions(graph, source))[-1]
        assert (tomb["tombstone"], tomb["merged_into"], tomb["lines"]) == ("true", target, ["x"])
        assert str(result.get("retired_on_your_branch", [""])[0]).startswith(f"{source}@"), result

    async def test_compares_the_caller_s_hash_with_the_text_the_branch_sees(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, target, source = await _two_entries_on_main(tmp_path, graph)
        head_hash = await _hash(graph, target)
        await world.cut("x")
        edited = await update_knowledge(
            graph, PID, target, content="edited on x", author_ids=[AUTHOR], writer=_from("x"),
        )
        await world.settle()

        refused = await _merge(graph, target, source, "x", expected_content_hash=head_hash)
        merged = await _merge(graph, target, source, "x", expected_content_hash=edited["content_hash"])

        assert refused.get("conflict") == "content_hash_mismatch", refused
        assert refused.get("current_content_hash") == edited["content_hash"], refused
        assert merged.get("hash_verified") is True and "error" not in merged, merged

    async def test_takes_the_tags_the_branch_sees_of_a_source(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, target, source = await _two_entries_on_main(tmp_path, graph)
        await world.cut("x")
        await update_knowledge(graph, PID, source, tags=["seen-on-x"], author_ids=[AUTHOR], writer=_from("x"))
        await world.settle()

        result = await _merge(graph, target, source, "x")

        assert "seen-on-x" in result.get("merged_tags", []), result
        assert "seen-on-x" in _parse_tags((await _revisions(graph, target))[-1]["tags"])
        assert "seen-on-x" not in _parse_tags((await _head(graph, target))["tags"]), "main's tags are untouched"

    async def test_refuses_a_source_the_branch_has_deleted(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, target, source = await _two_entries_on_main(tmp_path, graph)
        await world.cut("x")
        await delete_knowledge(graph, PID, source, caller_user_id=AUTHOR, writer=_from("x"))
        await world.settle()

        refused = await _merge(graph, target, source, "x")

        assert refused.get("precondition") == "deleted" and source in str(refused.get("error")), refused
        assert await _content(graph, target, "x") == _ORIGINAL, "nothing was written"

    async def test_refuses_a_target_the_branch_has_deleted(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, target, source = await _two_entries_on_main(tmp_path, graph)
        await world.cut("x")
        await delete_knowledge(graph, PID, target, caller_user_id=AUTHOR, writer=_from("x"))
        await world.settle()

        refused = await _merge(graph, target, source, "x")

        assert refused.get("precondition") == "deleted", refused
        assert await _content(graph, source, "x") == _SOURCE, "the source was not retired"


class TestAMergeOnTheEntriesOwnLine:
    async def test_changes_the_head_and_a_branch_cut_before_keeps_the_text_it_had(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, target, source = await _two_entries_on_main(tmp_path, graph)
        await world.cut("y")
        await world.main_moves("c1")

        result = await _merge(graph, target, source, "main")
        await world.settle()

        assert "error" not in result and "revision" not in result, result
        assert (await _head(graph, target))["content"] == _MERGED
        assert (await _head(graph, source))["merged_into"] == target, "the source's head is retired, as before"
        assert await _content(graph, target, "main") == _MERGED
        assert await _content(graph, target, "y") == _ORIGINAL, "the branch cut before reads the text it had"
        kept = (await _revisions(graph, target))[-1]
        assert (kept["content"], kept["lines"]) == (_ORIGINAL, ["main"])
        assert result.get("assembled_from_count") == 1, result


class TestAStoreByTitleFromABranch:
    async def test_says_how_long_the_text_it_replaced_was_on_that_branch(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, target = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        longer = "a much longer text, written on x alone"
        await update_knowledge(graph, PID, target, content=longer, author_ids=[AUTHOR], writer=_from("x"))
        await world.settle()

        stored = await create_knowledge(
            graph, PID, "note", "the entry", "short", author_ids=[AUTHOR],
            anchors=[BranchAnchor(repo_id=REPO, branch="x", commit_sha="")], upsert_by_title=SeenFrom(_from("x")),
        )

        assert stored.get("upserted") is True, stored
        assert stored.get("previous_length") == len(longer), "the length of the text x had, not of the head"
        assert (await _read(graph, target, "x") or {}).get("content") == "short"
