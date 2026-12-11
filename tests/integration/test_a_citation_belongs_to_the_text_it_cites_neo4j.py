"""A citation belongs to the text it cites, and its TOUCHED links are the entry's union, each marked by its text
(ADR-233 BR-D4; BR-4.3c-2b-3).

An edit from a line that is not the entry's own is recorded as a revision of that line, and the write answers with
the revision's address (``revision``: ``<entry>@<n>``). The files that edit rests on are a statement about the
revision's text, not the head's: the citation (``provenance_files``, ``provenance_basis``, ``provenance_source``) is
kept on the revision the address names, and the head keeps its own. The links to code stay with the entry (BR-D4):
an entry has one ``TOUCHED`` edge per file, and the edge names every text that cites the file (``texts``), so a
citation replaced for one text takes away only that text's mark, and an edge no text names any more goes.

Each case is on an input where a citation recorded on entries only answers differently:

- the address of a revision is found, and the citation lands on it while the head keeps its own (on entries only the
  address names nothing: "not found");
- a text's citation replaced takes away only its own marks — the head's links stay, a file both cite keeps the other
  text's mark (a statement replacing the entry's whole set takes the head's links with it);
- an edge written before the marks belongs to the head (``coalesce(texts, [head])``);
- ``only_if_absent`` reads the citation of the text it writes, not the head's;
- a store by title recorded as a revision cites the revision;
- the copy a head edit on its own line keeps of the prior text keeps that text's citation and its marks;
- the uncommitted-work mark of a revision reads the revision's own citation, not its entry's;
- a text deleted on its line, and an address nobody wrote, take no citation.

Edits and deletions are the product's own over a real git history swept by ``sync_branches``, with
; one control runs with
it off, where the head takes everything as it does today.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.lifecycle import delete_knowledge
from graph_service.domain.knowledge.provenance_links import record_knowledge_provenance
from graph_service.domain.knowledge.write_scope import SeenFrom
from graph_service.domain.provenance import BASIS_CITED, BASIS_SESSION_WINDOW, Citation
from graph_service.domain.uncommitted import STATE_READ, TreeState, record_written_over

from tests.integration import test_the_branch_sweep_carries_a_revision_s_anchors_neo4j as sweep_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import AUTHOR, PID, REPO
from tests.integration.test_the_branch_sweep_carries_a_revision_s_anchors_neo4j import _edit, _Lines, _world, _write

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The sweep test's fixture: one Neo4j graph emptied around each case.
graph = sweep_world.graph

_FILES = ("svc/a.py", "svc/b.py", "svc/c.py")


def _file_fqn(path: str) -> str:
    return f"{PID}::file/{REPO}/{path}"


async def _files(graph: Neo4jRepository) -> None:
    """The files the citations name, as the analysis stores them: the repository's root before the path."""
    for path in _FILES:
        await graph.query(
            "CREATE (f:Entity:File {fqn: $fqn, project_id: $pid, path: $stored, name: $name})",
            fqn=_file_fqn(path), pid=PID, stored=f"{REPO}/{path}", name=path.rsplit("/", 1)[-1],
        )


async def _cite(
    graph: Neo4jRepository, text: str, *paths: str, only_if_absent: bool = False, basis: str = BASIS_CITED,
) -> dict[str, Any]:
    return await record_knowledge_provenance(
        graph, PID, text, citation=Citation(paths=list(paths), repo_roots=(REPO,), basis=basis),
        only_if_absent=only_if_absent,
    )


async def _citation(graph: Neo4jRepository, text: str) -> list[str] | None:
    rows = await graph.query(
        "MATCH (t {fqn: $fqn}) WHERE t:KnowledgeEntry OR t:KnowledgeRevision RETURN t.provenance_files AS files",
        fqn=text,
    )
    files = rows[0]["files"]
    return json.loads(files) if files else None


async def _touched(graph: Neo4jRepository, entry: str) -> dict[str, set[str]]:
    """The entry's TOUCHED links: file path → the texts that cite it (an unmarked edge is the head's)."""
    rows = await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn})-[r:TOUCHED]->(f:File) "
        "RETURN f.path AS path, coalesce(r.texts, [k.fqn]) AS texts",
        fqn=entry,
    )
    return {str(row["path"]).removeprefix(f"{REPO}/"): set(row["texts"]) for row in rows}


async def _edited_on_x(graph: Neo4jRepository, tmp_path: Path) -> tuple[_Lines, str, str]:
    """An entry on main citing a.py, edited from x: the world, the entry, the revision x wrote."""
    world = await _world(tmp_path, graph)
    await _files(graph)
    entry = await _write(graph, "the entry")
    assert (await _cite(graph, entry, "svc/a.py"))["recorded"]
    await world.cut("x")
    await world.settle()
    revision = str((await _edit(graph, entry, "x"))["revision"])
    assert revision.startswith(f"{entry}@"), revision
    return world, entry, revision


class TestTheCitationIsTheTexts:
    async def test_a_citation_of_a_revision_is_kept_on_the_revision(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        _, entry, revision = await _edited_on_x(graph, tmp_path)

        cited = await _cite(graph, revision, "svc/b.py")

        assert cited.get("recorded") is True, cited
        assert (cited["fqn"], cited.get("revision")) == (entry, revision), "the answer names the entry and the text"
        assert await _citation(graph, revision) == ["svc/b.py"]
        assert await _citation(graph, entry) == ["svc/a.py"], "the head's citation describes the head's text"

    async def test_a_revision_keeps_the_citation_of_the_text_it_was_edited_from(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """An edit that cites nothing has never cleared a citation: x's revision rests on what the head's text did,
        and joins the head's mark on that link."""
        _, entry, revision = await _edited_on_x(graph, tmp_path)

        assert await _citation(graph, revision) == ["svc/a.py"]
        assert await _touched(graph, entry) == {"svc/a.py": {entry, revision}}

    async def test_only_if_absent_reads_the_citation_of_the_text_it_writes(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The hook's backfill: the revision cites b.py, the head nothing — the head is filled, the revision kept."""
        world = await _world(tmp_path, graph)
        await _files(graph)
        entry = await _write(graph, "the entry")
        await world.cut("x")
        await world.settle()
        revision = str((await _edit(graph, entry, "x"))["revision"])
        assert (await _cite(graph, revision, "svc/b.py"))["recorded"]

        on_revision = await _cite(graph, revision, "svc/c.py", only_if_absent=True, basis=BASIS_SESSION_WINDOW)
        on_head = await _cite(graph, entry, "svc/c.py", only_if_absent=True, basis=BASIS_SESSION_WINDOW)

        assert on_revision.get("recorded") is False, on_revision
        assert on_head.get("recorded") is True, on_head
        assert (await _citation(graph, revision), await _citation(graph, entry)) == (["svc/b.py"], ["svc/c.py"])

    async def test_a_store_by_title_recorded_as_a_revision_cites_the_revision(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world = await _world(tmp_path, graph)
        await _files(graph)
        entry = await _write(graph, "the entry")
        assert (await _cite(graph, entry, "svc/a.py"))["recorded"]
        await world.cut("x")
        await world.settle()

        stored = await create_knowledge(
            graph, PID, "note", "the entry", "stored again on x", author_ids=[AUTHOR],
            anchors=[BranchAnchor(repo_id=REPO, branch="x", commit_sha="")],
            upsert_by_title=SeenFrom(visibility.WriterLine(branch="x", repo_id=REPO)),
            citation=Citation(paths=["svc/b.py"], repo_roots=(REPO,)),
        )

        assert isinstance(stored, dict) and stored.get("revision"), stored
        assert stored["provenance"].get("revision") == stored["revision"], stored["provenance"]
        assert await _citation(graph, str(stored["revision"])) == ["svc/b.py"]
        assert await _citation(graph, entry) == ["svc/a.py"]

    async def test_the_copy_of_a_head_edited_on_its_own_line_keeps_the_head_s_citation(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world = await _world(tmp_path, graph)
        await _files(graph)
        entry = await _write(graph, "the entry")
        assert (await _cite(graph, entry, "svc/a.py"))["recorded"]
        await world.settle()

        assert "revision" not in await _edit(graph, entry, "main"), "the head took the edit"
        rows = await graph.query(
            "MATCH (r:KnowledgeRevision {entry_fqn: $fqn}) RETURN r.fqn AS fqn ORDER BY r.revision DESC LIMIT 1",
            fqn=entry,
        )
        kept = str(rows[0]["fqn"])

        assert await _citation(graph, kept) == ["svc/a.py"], "the copy is the prior text, and that text cited a.py"
        assert await _touched(graph, entry) == {"svc/a.py": {entry, kept}}


class TestTheLinksAreTheEntrysUnion:
    async def test_a_text_s_citation_replaced_takes_away_only_its_own_marks(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        _, entry, revision = await _edited_on_x(graph, tmp_path)

        await _cite(graph, revision, "svc/b.py")
        assert await _touched(graph, entry) == {"svc/a.py": {entry}, "svc/b.py": {revision}}

        await _cite(graph, revision, "svc/c.py")
        assert await _touched(graph, entry) == {"svc/a.py": {entry}, "svc/c.py": {revision}}

        await _cite(graph, revision, "svc/a.py")
        assert await _touched(graph, entry) == {"svc/a.py": {entry, revision}}

        await _cite(graph, entry, "svc/c.py")
        assert await _touched(graph, entry) == {"svc/a.py": {revision}, "svc/c.py": {entry}}

    async def test_an_edge_written_before_the_marks_is_the_head_s(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        _, entry, revision = await _edited_on_x(graph, tmp_path)
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn})-[r:TOUCHED]->() REMOVE r.texts", fqn=entry,
        )

        await _cite(graph, revision, "svc/b.py")
        assert await _touched(graph, entry) == {"svc/a.py": {entry}, "svc/b.py": {revision}}

        await _cite(graph, entry, "svc/b.py")
        assert await _touched(graph, entry) == {"svc/b.py": {entry, revision}}


class TestWhatTakesNoCitation:
    async def test_a_text_deleted_on_its_line_and_an_address_nobody_wrote_are_not_found(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world = await _world(tmp_path, graph)
        await _files(graph)
        entry = await _write(graph, "the entry")
        await world.cut("x")
        await world.settle()
        deleted = await delete_knowledge(
            graph, PID, entry, caller_user_id=AUTHOR, writer=visibility.WriterLine(branch="x", repo_id=REPO),
        )
        tombstone = str(deleted["revision"])

        assert (await _cite(graph, tombstone, "svc/b.py")).get("not_found") is True
        assert (await _cite(graph, f"{entry}@99", "svc/b.py")).get("not_found") is True
        assert (await _cite(graph, entry, "svc/b.py")).get("recorded") is True, "control: the live head takes it"


class TestTheMarkOfARevision:
    async def test_the_uncommitted_mark_of_a_revision_reads_the_revision_s_own_citation(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The revision cites a file nobody committed; its entry cites none. What the revision is about is its own
        citation: the reading over the dirty file keeps that file."""
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        await world.cut("x")
        await world.settle()
        revision = str((await _edit(graph, entry, "x"))["revision"])
        await graph.query(
            "MATCH (r:KnowledgeRevision {fqn: $fqn}) SET r.provenance_files = $files, r.provenance_basis = $basis",
            fqn=revision, files=json.dumps(["svc/new_module.py"]), basis=BASIS_CITED,
        )

        assert await record_written_over(
            graph, project_id=PID, entry_fqn=revision, repo_roots=(REPO,),
            tree=TreeState(state=STATE_READ, head=world.branches["x"], dirty=("svc/new_module.py",)),
        )

        rows = await graph.query(
            "MATCH (r:KnowledgeRevision {fqn: $fqn}) RETURN r.uncommitted_files AS f", fqn=revision,
        )
        assert "svc/new_module.py" in json.loads(rows[0]["f"] or "{}"), rows
