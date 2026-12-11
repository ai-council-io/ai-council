"""A replacement reaches the code its replaced entry spoke for (R-KR-25), on a real Neo4j.

Before 2026-10-14 the reader of a file whose only entry review had marked REPLACED got that entry —
whole, with «Replaced by B» beside it — and B's title as a pointer; B's body arrived only where B's
own anchors pointed. The requirement's second half, "the replacement inherits the replaced entry's
anchors", was done by no road.

Inheritance is resolved when the reader reads, not written as edges: a copy of `DOCUMENTS` would be
erased by the next relink of B, is not scoped to the line the replacement holds on, would survive an
undo, and would make B speak for the code and silence R-KR-32. `claim_delivery.deliver` reads each
replacement of a speaking entry (`knowledge.reads.knowledge_by_address`), puts it right before the entry it
replaces with ``inherited_from``, and follows a chain to `INHERITANCE_DEPTH`.

WHAT TURNS THESE RED: the replacement not delivered to the replaced entry's file; delivered after it
(it must take its rank); delivered on a line where the replacement does not hold; a deleted, archived
or someone else's draft replacement delivered; a chain stopped at its first link; R-KR-32 silenced by
the inherited entry; the brief missing what the hook carries; a delivery whose statements grow with
the entries it inherits.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.claim_delivery import INHERITANCE_DEPTH, deliver
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claims import CodeCheck, Supersession, apply_claim_delta, claims_for_reader
from graph_service.domain.knowledge import reads as knowledge_reads
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl

from tests.integration.test_a_reader_is_told_each_entry_s_position_neo4j import (
    MAIN,
    METHOD,
    PID,
    REPO_ID,
    WRITTEN,
    _apply,
    _briefing,
    _by_title,
    _context,
    _entry,
    _op,
    graph,  # noqa: F401 — the fixture: main ← feat, one file whose method feat changed
)
from tests.scale_profile import ENTRIES_DOCUMENTING_ONE_ENTITY, HEADROOM, REPLACEMENT_CHAIN_LONGEST

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-25")]

OTHER = "python_function/elsewhere.handler"


async def _elsewhere(repo: Neo4jRepository, name: str, **props: Any) -> str:  # noqa: ANN401
    """An entry about OTHER code, visible from main — the file the reader opens names nothing of it."""
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.query(
        "MERGE (g:Entity:Function {fqn: $g}) SET g.project_id = $pid, g.name = 'handler' "
        "MERGE (k:Entity:KnowledgeEntry {fqn: $k}) "
        "SET k.project_id = $pid, k.title = $name, k.type = 'note', k.content = 'body of ' + $name, "
        "    k.format = 'markdown', k.content_hash = 'h1', k.updated_at = $w, k.created_at = $w, k += $props "
        "MERGE (k)-[:DOCUMENTS]->(g) "
        "WITH k MATCH (b:Branch {fqn: $main}) "
        "MERGE (k)-[:ANCHORED_IN {anchor_state: 'anchored', incarnation: '1'}]->(b)",
        g=f"{PID}::{OTHER}", k=fqn, pid=PID, name=name, w=WRITTEN, main=MAIN, props=props,
    )
    return fqn


async def _position(repo: Neo4jRepository, entry: str, branch: str = "main") -> str:
    claim = (await claims_for_reader(
        repo, project_id=PID, repo_id=REPO_ID, branch=branch, entry_fqns=[entry],
    ))[entry].claim
    assert claim is not None, f"{entry} holds no position on {branch}"
    return claim.fqn


async def _replace(repo: Neo4jRepository, newer: str, older: str, *, branch: str = "main") -> None:
    """Review's answer «newer replaces older», applied on ``branch`` as the applier writes it."""
    commit = "c-main" if branch == "main" else "c-feat"
    outcome = await apply_claim_delta(repo, line=ReviewLine(PID, REPO_ID, branch), ops=[
        _op(newer, check=CodeCheck(commit=commit),
            supersedes=(Supersession(await _position(repo, older, branch), commit),)),
    ])
    assert not outcome.refused, outcome.refused


async def _replaced_on_the_file(repo: Neo4jRepository) -> tuple[str, str]:
    old = await _entry(repo, "old")
    await _apply(repo, _op(old))
    new = await _elsewhere(repo, "new")
    await _replace(repo, new, old)
    return old, new


class TestAReplacementTakesThePlaceOfWhatItReplaced:
    async def test_the_reader_of_the_replaced_entry_s_file_gets_the_replacement_before_it(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        old, new = await _replaced_on_the_file(graph)

        result = await _context(graph)

        assert [k["title"] for k in result["knowledge"]] == ["new", "old"], (
            "the replacement is missing, or arrives after the entry it replaces"
        )
        delivered = _by_title(result)
        assert delivered["new"]["inherited_from"] == [{"fqn": old, "title": "old"}]
        assert "inherited_from" not in delivered["old"], "the replaced entry was marked as inherited"
        assert delivered["old"]["claim"]["standing"] == "superseded"
        assert [r["fqn"] for r in result["replaced_approach"]] == [new], (
            "the inherited replacement silenced R-KR-32: it does not speak for this code by its anchors"
        )
        assert result["knowledge_candidates"] == 2

    async def test_a_replacement_on_another_line_reaches_only_that_line_s_reader(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        old = await _entry(graph, "old")
        await _apply(graph, _op(old))
        new = await _elsewhere(graph, "new")
        await _replace(graph, new, old, branch="feat")

        on_main = [k["title"] for k in (await _context(graph, "main"))["knowledge"]]
        on_feat = [k["title"] for k in (await _context(graph, "feat"))["knowledge"]]

        assert on_main == ["old"], "a replacement decided on feat reached a reader on main"
        assert on_feat == ["new", "old"]

    @pytest.mark.parametrize(
        "props",
        [
            {"deleted_at": WRITTEN},
            {"archived_at": WRITTEN},
            {"is_draft": "true", "draft_owner_id": "somebody-else"},
        ],
        ids=["deleted", "archived", "another-person-s-draft"],
    )
    async def test_a_replacement_the_reader_may_not_be_given_is_not_inherited(
        self, graph: Neo4jRepository, props: dict[str, str],  # noqa: F811
    ) -> None:
        old, new = await _replaced_on_the_file(graph)
        await graph.query("MATCH (k:KnowledgeEntry {fqn: $k}) SET k += $p", k=new, p=props)

        assert [k["title"] for k in (await _context(graph))["knowledge"]] == ["old"]

    async def test_a_chain_of_replacements_arrives_newest_first(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        old, new = await _replaced_on_the_file(graph)
        newer = await _elsewhere(graph, "newer")
        await _replace(graph, newer, new)

        delivered = (await _context(graph))["knowledge"]

        assert [k["title"] for k in delivered] == ["newer", "new", "old"]
        assert _by_title({"knowledge": delivered})["newer"]["inherited_from"] == [{"fqn": new, "title": "new"}]

    async def test_the_brief_carries_the_replacement_too(self, graph: Neo4jRepository) -> None:  # noqa: F811
        """The other road of the same delivery: `GetKnowledgeForBriefing`, the handler itself."""
        old, _new = await _replaced_on_the_file(graph)

        brief = await _briefing(GraphServiceImpl(repository=graph))

        assert [e["title"] for e in brief["entries"]] == ["new", "old"]
        assert brief["entries"][0]["inherited_from"] == [{"fqn": old, "title": "old"}]
        assert json.dumps(brief)  # the payload crosses the wire as JSON


async def test_ten_times_the_entries_one_code_has_inherit_in_a_fixed_number_of_statements(
    graph: Neo4jRepository,  # noqa: F811
) -> None:
    """``ENTRIES_DOCUMENTING_ONE_ENTITY`` × ``HEADROOM`` replaced entries handed to `deliver`, each
    replaced by an entry about other code, and one of them down a chain ``HEADROOM`` ×
    ``REPLACEMENT_CHAIN_LONGEST`` long: the statements do not grow with the entries, and the chain
    stops at `INHERITANCE_DEPTH`."""
    count = HEADROOM * ENTRIES_DOCUMENTING_ONE_ENTITY
    chain = HEADROOM * REPLACEMENT_CHAIN_LONGEST
    olds = [f"{PID}::knowledge/note/old-{i}" for i in range(count)]
    news = [f"{PID}::knowledge/note/new-{i}" for i in range(count)]
    links = [f"{PID}::knowledge/note/link-{i}" for i in range(chain)]
    await graph.query(
        "UNWIND $rows AS row MERGE (k:Entity:KnowledgeEntry {fqn: row.fqn}) "
        "SET k.project_id = $pid, k.title = row.title, k.type = 'note', k.content = 'b', "
        "    k.format = 'markdown', k.content_hash = 'h1', k.updated_at = $w, k.created_at = $w "
        "WITH k MATCH (b:Branch {fqn: $main}) "
        "MERGE (k)-[:ANCHORED_IN {anchor_state: 'anchored', incarnation: '1'}]->(b)",
        rows=[{"fqn": f, "title": f.rsplit("/", 1)[-1]} for f in olds + news + links],
        pid=PID, w=WRITTEN, main=MAIN,
    )
    ops = [_op(f, check=CodeCheck(commit="c-main", fingerprints={METHOD: "fp-main"})) for f in olds]
    await apply_claim_delta(graph, line=ReviewLine(PID, REPO_ID, "main"), ops=ops)
    positions = {
        f: c.claim.fqn for f, c in (await claims_for_reader(
            graph, project_id=PID, repo_id=REPO_ID, branch="main", entry_fqns=olds,
        )).items() if c.claim is not None
    }
    await apply_claim_delta(graph, line=ReviewLine(PID, REPO_ID, "main"), ops=[
        _op(new, check=CodeCheck(commit="c-main"), supersedes=(Supersession(positions[old], "c-main"),))
        for old, new in zip(olds, news, strict=True)
    ])
    previous = news[0]
    for link in links:
        await _replace(graph, link, previous)
        previous = link

    asked: list[str] = []
    real_query = graph.query

    async def counting(cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        asked.append(cypher)
        return await real_query(cypher, **params)

    async def read(addresses: list[str]) -> list[dict[str, Any]]:
        return await knowledge_reads.knowledge_by_address(
            graph, PID, [f"{PID}::{METHOD}"], addresses,
            line=visibility.ReaderLine(branch="main", repo_id=REPO_ID), apply_branch_scope=True,
        )

    async def statements(entries: list[str]) -> tuple[int, float, Any]:
        asked.clear()
        graph.query = counting  # type: ignore[method-assign]
        started = time.monotonic()
        try:
            delivery = await deliver(
                graph, [{"fqn": f, "title": f.rsplit("/", 1)[-1]} for f in entries],
                project_id=PID, line=visibility.ReaderLine(branch="main", repo_id=REPO_ID),
                apply_branch_scope=True, read_inherited=read,
            )
        finally:
            graph.query = real_query  # type: ignore[method-assign]
        return len(asked), time.monotonic() - started, delivery

    few, _, _ = await statements(olds[:3])
    many, took, delivery = await statements(olds)

    assert len(delivery.inherited) == count + min(chain, INHERITANCE_DEPTH - 1), (
        "every replacement and the chain up to its bound were not all inherited"
    )
    assert many == few, f"{few} statements for 3 entries, {many} for {count}: the read went entry by entry"
    assert took < 30, f"{count} inherited entries took {took:.1f}s"
