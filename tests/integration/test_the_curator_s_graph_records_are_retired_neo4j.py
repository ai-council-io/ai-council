"""The removed curator's and judge's graph records, settled at start, on a real Neo4j (KC-2.21).

Planted in the shape their writers stored them (`tests/judge_records.py`; the stand held 892
verdicts, 698 of them confident acquittals, 2 260 curator actions and 1 judged link beside 39
declared ones on 2026-10-07): one confident acquittal, one accusation, one unsure verdict, three
journal rows, four `:CONTRADICTS` edges — judged, `polarity`, one with no source, one declared
by the product's own writer — and the freshness stamp `CheckFreshness` left on entries (397 of
3 924 stamped on the stand): a whole stamp on one entry, a lone verdict on another.

What must hold, each read back from the graph rather than from the pass's counts:

- the acquittal survives as `:KnowledgeReviewAcquittal` with what the calibration reads, and the
  calibration draws it as a known negative beside the declared replacement — the reader the pass
  keeps it for;
- every other verdict, every journal row and every undeclared edge is gone;
- the declared supersession is untouched;
- no entry keeps a freshness property, and the stamped ones keep their `updated_at` and
  `content_hash` — the removal is not an edit;
- a second start finds nothing and changes nothing.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.claim_review_calibration import (
    ACQUITTAL_LABEL,
    PROBE_REPLACED,
    PROBE_UNREPLACED_JUDGED,
    draw_set,
)
from graph_service.domain.curation_retirement import (
    RETIRED_FRESHNESS_PROPERTIES,
    CurationRetirement,
    retire_curation_records,
)
from graph_service.domain.supersessions import DECLARED_SOURCE, declare_supersession
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.judge_records import JudgedPair, plant_curator_actions, plant_link, plant_verdicts

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "c1c1c1c1-2222-3333-4444-555555555555"
T0 = "2026-10-01T06:00:00+00:00"


def _fqn(name: str) -> str:
    return f"{PID}::knowledge/note/{name}"


def _hash(name: str) -> str:
    return f"h-{name}"


ACQUITTED = ("cache-ttl", "queue-depth")
ACCUSED = ("auth-on", "auth-off")
UNSURE = ("retry-a", "retry-b")
REPLACED = ("old-claim", "new-claim")


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            for name in (*ACQUITTED, *ACCUSED, *UNSURE, *REPLACED):
                await repo.upsert_node("KnowledgeEntry", _fqn(name), {
                    "project_id": PID, "title": f"title of {name}", "type": "note",
                    "content": "x", "content_hash": _hash(name),
                })
            await plant_verdicts(repo, PID, [
                JudgedPair(_fqn(ACQUITTED[0]), _hash(ACQUITTED[0]), _fqn(ACQUITTED[1]), _hash(ACQUITTED[1])),
                JudgedPair(_fqn(ACCUSED[0]), _hash(ACCUSED[0]), _fqn(ACCUSED[1]), _hash(ACCUSED[1]),
                           contradicts=True, reason="one says on, the other off"),
                JudgedPair(_fqn(UNSURE[0]), _hash(UNSURE[0]), _fqn(UNSURE[1]), _hash(UNSURE[1]),
                           confident=False),
            ], T0)
            await plant_curator_actions(repo, PID, 3)
            await plant_link(repo, _fqn(ACCUSED[0]), _fqn(ACCUSED[1]), source="judge")
            await plant_link(repo, _fqn(UNSURE[0]), _fqn(UNSURE[1]), source="polarity")
            await plant_link(repo, _fqn(ACQUITTED[0]), _fqn(ACCUSED[0]), source=None)
            await declare_supersession(repo, PID, _fqn(REPLACED[0]), _fqn(REPLACED[1]), "the TTL moved", T0)
            await repo.query(
                "MATCH (k:KnowledgeEntry {fqn: $f}) SET k.updated_at = $t, "
                "k.freshness_verdict = 'suspect', k.freshness_reason = 'two of three files moved', "
                "k.freshness_changed_files = '[\"a.py\", \"b.py\"]', "
                "k.freshness_checked_at = $t, k.freshness_checked_hash = $h",
                f=_fqn(ACCUSED[0]), t=T0, h=_hash(ACCUSED[0]),
            )
            await repo.query(
                "MATCH (k:KnowledgeEntry {fqn: $f}) SET k.updated_at = $t, k.freshness_verdict = 'fresh'",
                f=_fqn(UNSURE[0]), t=T0,
            )
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _count(repo: Neo4jRepository, cypher: str, **params: Any) -> int:  # noqa: ANN401
    rows = await repo.query(cypher, **params)
    return int(rows[0]["n"])


async def test_only_the_acquittal_and_the_declaration_survive_the_start(graph: Neo4jRepository) -> None:
    retired = await retire_curation_records(graph)

    assert retired == CurationRetirement(
        acquittals_kept=1, verdicts_deleted=2, curator_actions_deleted=3, links_deleted=3,
        freshness_stamps_removed=2,
    )
    assert await _count(graph, "MATCH (v:ContradictionVerdict) RETURN count(v) AS n") == 0
    assert await _count(graph, "MATCH (a:CuratorAction) RETURN count(a) AS n") == 0
    links = await graph.query(
        "MATCH (a)-[c:CONTRADICTS]->(b) RETURN c.source AS source, c.stale_fqn AS stale",
    )
    assert links == [{"source": DECLARED_SOURCE, "stale": _fqn(REPLACED[0])}]

    kept = await graph.query(
        f"MATCH (v:{ACQUITTAL_LABEL}) RETURN labels(v) AS labels, properties(v) AS p",
    )
    assert len(kept) == 1
    assert "Entity" in kept[0]["labels"] and "ContradictionVerdict" not in kept[0]["labels"]
    props = kept[0]["p"]
    assert props["fqn"].startswith(f"{PID}::knowledge-review-acquittal/")
    assert {props["fqn_a"], props["fqn_b"]} == {_fqn(ACQUITTED[0]), _fqn(ACQUITTED[1])}
    assert props["content_signature"] and props["judged_at"] == T0
    assert "contradicts" not in props and "confident" not in props, "only what the calibration reads"


async def test_the_calibration_draws_the_kept_acquittal_as_a_known_negative(graph: Neo4jRepository) -> None:
    await retire_curation_records(graph)

    drawn = await draw_set(graph, PID)

    kinds = sorted(probe.kind for probe in drawn.probes.values())
    assert kinds == sorted([PROBE_REPLACED, PROBE_UNREPLACED_JUDGED]), kinds
    negative = next(p for p in drawn.probes.values() if p.kind == PROBE_UNREPLACED_JUDGED)
    assert {negative.entry, negative.other} == {_fqn(ACQUITTED[0]), _fqn(ACQUITTED[1])}


async def test_an_edited_body_takes_the_pair_out_of_the_negatives(graph: Neo4jRepository) -> None:
    """Control for the draw above: the acquittal is about the bodies the judge read."""
    await retire_curation_records(graph)
    await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $f}) SET k.content_hash = 'h-edited-since'", f=_fqn(ACQUITTED[0]),
    )

    drawn = await draw_set(graph, PID)

    assert [p.kind for p in drawn.probes.values()] == [PROBE_REPLACED]


async def test_a_second_start_finds_nothing(graph: Neo4jRepository) -> None:
    await retire_curation_records(graph)

    again = await retire_curation_records(graph)

    assert again == CurationRetirement()
    assert not again.changed
    assert await _count(graph, f"MATCH (v:{ACQUITTAL_LABEL}) RETURN count(v) AS n") == 1



async def test_no_entry_keeps_a_freshness_stamp_and_none_reads_as_edited(graph: Neo4jRepository) -> None:
    await retire_curation_records(graph)

    rows = await graph.query(
        "MATCH (k:KnowledgeEntry) RETURN k.fqn AS fqn, keys(k) AS keys, "
        "k.updated_at AS updated_at, k.content_hash AS content_hash",
    )
    left = {row["fqn"]: sorted(set(row["keys"]) & set(RETIRED_FRESHNESS_PROPERTIES)) for row in rows}
    assert all(not props for props in left.values()), left
    stamped = {row["fqn"]: row for row in rows if row["fqn"] in (_fqn(ACCUSED[0]), _fqn(UNSURE[0]))}
    assert {fqn: (row["updated_at"], row["content_hash"]) for fqn, row in stamped.items()} == {
        _fqn(ACCUSED[0]): (T0, _hash(ACCUSED[0])),
        _fqn(UNSURE[0]): (T0, _hash(UNSURE[0])),
    }
