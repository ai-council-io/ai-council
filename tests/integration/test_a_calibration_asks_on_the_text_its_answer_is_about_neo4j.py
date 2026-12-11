"""A calibration probe stands on its line only while that line reads the text its known answer is about (ADR-233
BR-D5; BR-4.4d-3).

A set measures the reviewer against answers the base already holds: a declared replacement (`REPLACED_CYPHER`), an
acquitted pair (`JUDGED_CYPHER`), a declared-replaced entry bound to code (`CODE_OUTDATED_CYPHER`), an entry known to
hold its code at a position (`CODE_HOLDS_CYPHER`), and a finished set's answers carried into a new one
(`CARRIED_CYPHER`). Each answer is about the texts it was given on — the heads a declaration or an acquittal was made
over, the text a position or an answer was written about. With revisions a line can read another text of the same
entry: a probe there would ask the reviewer about a text the answer is not about, and score it against that answer.

The world: entries written on ``main``; a branch ``x`` edits or deletes some of them with the product's edit
() and is merged, so ``main`` reads ``x``'s text
of them while their heads stay as they were — the input where the head answers differently. Every probe is asked on
``main``. Each case carries its control: an entry no branch touched, drawn as before.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import claim_line_text
from graph_service.domain.anchors import complete_anchors_for_repo
from graph_service.domain.claim_review_calibration import (
    PROBE_CODE_HOLDS,
    PROBE_CODE_OUTDATED,
    PROBE_REPLACED,
    PROBE_UNREPLACED_JUDGED,
    build_calibration,
)
from graph_service.domain.curation_retirement import retire_curation_records
from graph_service.domain.supersessions import declare_supersession

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_code_task_asks_about_the_text_its_line_reads_neo4j import _delete_on
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    PID,
    REPO,
    _commit,
    _hash,
    _repo,
    _World,
    _write,
)
from tests.integration.test_the_review_sweep_takes_the_text_of_each_line_neo4j import _edit_on, _seen_hash
from tests.judge_records import JudgedPair, plant_verdicts

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

MAIN = f"{PID}::branch/{REPO}/main"
#: Long before the world's commits: the line's code is newer than every declaration (`code_predates_claim`).
T0 = datetime(2026, 1, 1, tzinfo=UTC).isoformat()


class _Base:
    """The world's entries by role, and what ``x`` did to them."""

    def __init__(self, world: _World, entries: dict[str, str]) -> None:
        self.world = world
        self.e = entries


async def _base(tmp_path: Path, graph: Neo4jRepository, names: list[str]) -> _Base:
    """``main`` with one entry per name, each a distinct text, anchored and settled."""
    await graph._ensure_indexes()  # noqa: SLF001 — the indexes the product creates at start (code-holds pins one)
    world = _World(graph, _repo(tmp_path))
    _commit(world.work, "c0")
    await world.sweep()
    entries = {name: await _write(graph, f"the entry {name}", f"what {name} says") for name in names}
    await world.settle()
    return _Base(world, entries)


async def _x_merged(base: _Base, *, edit: tuple[str, ...] = (), delete: tuple[str, ...] = ()) -> None:
    """``x`` cut from ``main`` edits ``edit`` and deletes ``delete``, and is merged: ``main`` reads ``x``'s text."""
    graph = base.world.graph
    heads = {name: await _hash(graph, base.e[name]) for name in edit}
    await base.world.cut("x")
    for name in edit:
        await _edit_on(graph, base.world, base.e[name], "x", f"what x says about {name}")
    for name in delete:
        await _delete_on(graph, base.world, base.e[name], "x")
    await base.world.merge("x")
    await base.world.settle()
    for name in edit:
        assert await _hash(graph, base.e[name]) == heads[name], "the input: x's edit left the head as it was"
        assert await _seen_hash(graph, base.e[name], "main") != heads[name], "the input: main reads x's text"


async def _main_is_worked_on(graph: Neo4jRepository) -> None:
    """What analysis leaves on the base line: anchors completed, the line is the base, its code newer than any
    declaration of the world."""
    await complete_anchors_for_repo(graph, project_id=PID, repo_id=REPO)
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    await graph.query(
        "MATCH (b:Branch {fqn: $main}) SET b.is_base = 'true', b.tip_committed_at = $later", main=MAIN, later=later,
    )


async def _probes(graph: Neo4jRepository, calibration: str) -> dict[tuple[str, str], tuple[str, str]]:
    """The probes of ``calibration``: (kind, entry) → (other entry, line name)."""
    rows = await graph.query(
        "MATCH (p:ClaimReviewProbe {calibration_fqn: $fqn}) MATCH (b:Branch {fqn: p.line_fqn}) "
        "RETURN p.kind AS kind, p.entry_fqn AS entry, coalesce(p.other_entry_fqn, '') AS other, b.name AS line",
        fqn=calibration,
    )
    return {(str(r["kind"]), str(r["entry"])): (str(r["other"]), str(r["line"])) for r in rows}


async def _declare(base: _Base, *pairs: tuple[str, str]) -> None:
    """``stale`` is replaced by ``replacement``, declared from ``main`` where both heads stand."""
    for stale, replacement in pairs:
        declared = await declare_supersession(base.world.graph, PID, base.e[stale], base.e[replacement], "newer", T0)
        assert "error" not in declared, declared


def _pairs_in(probes: dict[tuple[str, str], tuple[str, str]], kind: str) -> set[frozenset[str]]:
    return {frozenset((entry, other)) for (k, entry), (other, _) in probes.items() if k == kind}


class TestADeclaredReplacement:
    async def test_is_asked_only_where_the_line_reads_both_texts_it_was_declared_over(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """Four declarations: the replaced side edited on ``x``, the replacement edited, the replaced side deleted —
        each merged — and one nobody touched (the control)."""
        base = await _base(tmp_path, graph, ["s1", "r1", "s2", "r2", "s3", "r3", "s4", "r4"])
        await _declare(base, ("s1", "r1"), ("s2", "r2"), ("s3", "r3"), ("s4", "r4"))
        await _x_merged(base, edit=("s1", "r2"), delete=("s3",))
        await _main_is_worked_on(graph)

        report = await build_calibration(graph, PID, code=[])

        assert report.built, report.reason
        pairs = _pairs_in(await _probes(graph, report.calibration_fqn), PROBE_REPLACED)
        e = base.e
        assert frozenset((e["s4"], e["r4"])) in pairs, "the control: a declaration nobody touched is asked"
        assert frozenset((e["s1"], e["r1"])) not in pairs, "main reads another text of the replaced entry"
        assert frozenset((e["s2"], e["r2"])) not in pairs, "main reads another text of the replacement"
        assert frozenset((e["s3"], e["r3"])) not in pairs, "main reads the replaced entry as deleted"
        assert report.without_line == 3, "the three left out are counted, as a probe with no line is"


class TestAnAcquittedPair:
    async def test_is_asked_only_where_the_line_reads_both_texts_the_judge_read(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        base = await _base(tmp_path, graph, ["s", "r", "a1", "b1", "a2", "b2"])
        await _declare(base, ("s", "r"))
        e = base.e
        await plant_verdicts(graph, PID, [
            JudgedPair(e[a], await _hash(graph, e[a]), e[b], await _hash(graph, e[b]))
            for a, b in (("a1", "b1"), ("a2", "b2"))
        ], T0)
        assert (await retire_curation_records(graph)).acquittals_kept == 2
        await _x_merged(base, edit=("a1",))
        await _main_is_worked_on(graph)

        report = await build_calibration(graph, PID, code=[])

        pairs = _pairs_in(await _probes(graph, report.calibration_fqn), PROBE_UNREPLACED_JUDGED)
        assert frozenset((e["a2"], e["b2"])) in pairs, "the control: an acquittal nobody touched is asked"
        assert frozenset((e["a1"], e["b1"])) not in pairs, "main reads another text than the one judged"


async def _bind_to_code(graph: Neo4jRepository, entry: str, n: int) -> None:
    """``entry`` documents function ``n``, written against its file as the file still is."""
    await graph.query(
        "MERGE (f:Function {fqn: $pid + '::python_function/m.f' + toString($n)}) "
        "SET f:Entity, f:BaseEntity, f.project_id = $pid, f.name = 'f' + toString($n), "
        "    f.file_path = 'repo/m' + toString($n) + '.py', f.ast_fingerprint = 'fp-' + toString($n) "
        "MERGE (file:Entity:File {fqn: $pid + '::file/repo/m' + toString($n) + '.py'}) "
        "SET file.project_id = $pid, file.path = 'repo/m' + toString($n) + '.py', "
        "    file.name = 'm' + toString($n) + '.py', file.file_fingerprint = 'fp-file-' + toString($n) "
        "WITH f MATCH (k:KnowledgeEntry {fqn: $entry}) MERGE (k)-[:DOCUMENTS]->(f) "
        "SET k.uncommitted_state = 'read', k.uncommitted_over = 'c-main', k.written_against = $against",
        pid=PID, n=n, entry=entry, against=json.dumps({f"repo/m{n}.py": f"fp-file-{n}"}),
    )


async def _holds_on_main(graph: Neo4jRepository, entry: str, n: int) -> None:
    """``entry``'s position on ``main`` for its head's text, its function's code as it still is (detection 0)."""
    await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $entry}) MATCH (b:Branch {fqn: $main}) "
        "MERGE (c:KnowledgeClaim {fqn: k.fqn + '@main'}) "
        "SET c:Entity, c.project_id = $pid, c.kind = '', c.entry_hash = k.content_hash, c.verified_commit = 'c-main', "
        "    c.archived_at = '', c.verified_fingerprints = $prints "
        "MERGE (k)-[:HAS_CLAIM]->(c) MERGE (c)-[on:CLAIMED_ON]->(b) SET on.incarnation = '1'",
        entry=entry, main=MAIN, pid=PID, prints=json.dumps({f"python_function/m.f{n}": f"fp-{n}"}),
    )


class TestACodeProbe:
    async def test_a_declared_replaced_entry_is_asked_only_where_the_line_reads_the_text_declared_over(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        base = await _base(tmp_path, graph, ["s1", "r1", "s2", "r2"])
        await _declare(base, ("s1", "r1"), ("s2", "r2"))
        await _bind_to_code(graph, base.e["s1"], 1)
        await _bind_to_code(graph, base.e["s2"], 2)
        await _x_merged(base, edit=("s1",))
        await _main_is_worked_on(graph)

        report = await build_calibration(graph, PID)

        probes = await _probes(graph, report.calibration_fqn)
        assert (PROBE_CODE_OUTDATED, base.e["s2"]) in probes, "the control: a declaration nobody touched"
        assert (PROBE_CODE_OUTDATED, base.e["s1"]) not in probes, "main reads another text than the one declared"

    async def test_an_entry_known_to_hold_is_asked_only_where_the_line_reads_the_text_of_its_position(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        base = await _base(tmp_path, graph, ["s", "r", "h1", "h2"])
        await _declare(base, ("s", "r"))
        for n, name in enumerate(("h1", "h2"), start=1):
            await _bind_to_code(graph, base.e[name], n)
        await _x_merged(base, edit=("h1",))
        for n, name in enumerate(("h1", "h2"), start=1):
            await _holds_on_main(graph, base.e[name], n)
        await _main_is_worked_on(graph)

        report = await build_calibration(graph, PID)

        probes = await _probes(graph, report.calibration_fqn)
        assert (PROBE_CODE_HOLDS, base.e["h2"]) in probes, "the control: an entry nobody touched"
        assert (PROBE_CODE_HOLDS, base.e["h1"]) not in probes, (
            "the position is about the head's text, and main reads x's"
        )


class TestTwoAnswersAboutOneEntryOnOneLine:
    async def test_only_the_one_about_the_text_the_line_reads_stands(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """Two answers about one entry on one line, each about another text of it — two finished probes asked
        before and after an edit, say. Each is judged by its own text: neither may borrow the other's hash."""
        base = await _base(tmp_path, graph, ["e"])
        entry = base.e["e"]
        head = await _hash(graph, entry)
        await _x_merged(base, edit=("e",))
        main_reads = await _seen_hash(graph, entry, "main")

        kept = await claim_line_text.kept_on_their_lines(graph, PID, {
            "about the head": (MAIN, ((entry, head),)),
            "about main's text": (MAIN, ((entry, main_reads),)),
        })

        assert kept == {"about main's text"}


async def _answered(graph: Neo4jRepository, calibration: str) -> None:
    """Every probe of ``calibration`` answered about the texts it was raised on; the set finished."""
    await graph.query(
        "MATCH (p:ClaimReviewProbe {calibration_fqn: $fqn}) "
        "OPTIONAL MATCH (n:KnowledgeEntry {fqn: p.other_entry_fqn}) "
        "SET p.status = 'answered', p.other_reviewed_hash = n.content_hash, p.answered_by = ['reviewer'], "
        "    p.answered_by_part = []",
        fqn=calibration,
    )


async def _carried(graph: Neo4jRepository, calibration: str) -> set[frozenset[str]]:
    rows: list[dict[str, Any]] = await graph.query(
        "MATCH (p:ClaimReviewProbe {calibration_fqn: $fqn}) WHERE p.carried_from IS NOT NULL "
        "RETURN p.entry_fqn AS entry, coalesce(p.other_entry_fqn, '') AS other",
        fqn=calibration,
    )
    return {frozenset((str(r["entry"]), str(r["other"]))) for r in rows}


class TestACarriedAnswer:
    async def test_is_carried_only_where_its_line_still_reads_the_texts_it_was_given(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        base = await _base(tmp_path, graph, ["s1", "r1", "s2", "r2"])
        await _declare(base, ("s1", "r1"), ("s2", "r2"))
        await _main_is_worked_on(graph)
        first = await build_calibration(graph, PID, code=[])
        assert first.built and first.replaced == 2, first
        await _answered(graph, first.calibration_fqn)
        await _x_merged(base, edit=("s1",))
        await _main_is_worked_on(graph)

        second = await build_calibration(
            graph, PID, code=[], carry_from=first.calibration_fqn, now=datetime.now(UTC) + timedelta(seconds=1),
        )

        carried = await _carried(graph, second.calibration_fqn)
        e = base.e
        assert frozenset((e["s2"], e["r2"])) in carried, "the control: an answer about texts main still reads"
        assert frozenset((e["s1"], e["r1"])) not in carried, "main reads another text than the one answered about"
        assert second.carried == 1
