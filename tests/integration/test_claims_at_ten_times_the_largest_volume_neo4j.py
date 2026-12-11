"""Knowledge claims at ten times the largest measured volume, against a real Neo4j (ADR-195, KC-2.2).

What grows, each from `tests/scale_profile.py`:

- the lines a reader draws from — every branch merged into the reader's line sits at its
  distance (huge-crm: 2 599 branches; here 25 990, all merged into main, written by the sweep's own
  writer `sync_branches`);
- the entries one read asks about (the most a reader was shown whole in a day: 252; here 2 520);
- the operations one delta carries — the same 2 520, as two deltas: half the entries, then the
  other half replacing them one for one.

The pure half of the read — walking the relation rows once rather than once per entry — is held
at the same size and seen red in `test_a_claim_is_its_entry_s_position_on_a_line.py`. This file
holds what only the database can: that the reachability walk, a line list of 25 991 FQNs and a
transaction of 2 520 operations answer, and answer correctly. The timings are printed with `-s`;
the bounds are generous on purpose — they catch a statement that degrades into a scan of the
graph, not a slow machine.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branches import BranchSpec, MergeSpec, sync_branches
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claims import (
    ClaimContent,
    ClaimOp,
    CodeCheck,
    Supersession,
    apply_claim_delta,
    claims_for_reader,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, HUGE_CRM, WHOLE_SHOWN_TO_ONE_READER_IN_A_DAY

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "66666666-6666-6666-6666-666666666666"
REPO = "77777777-7777-7777-7777-777777777777"
LINES = HEADROOM * HUGE_CRM.branches
ENTRIES = HEADROOM * WHOLE_SHOWN_TO_ONE_READER_IN_A_DAY

#: Seconds, per step. A delta of 1 260 replacing operations took 16.6 s on a development machine
#: (2026-10-01) and 122.1 s when each operation sent the reachable line list — 25 991 FQNs — to
#: the store twice; the bound sits between the two, so that version is red here. The read took
#: 2.5 s; its bound catches a statement degrading into a scan of the graph, not a slow machine.
READ_BOUND_S = 30
DELTA_BOUND_S = 60

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _add(entry: str, commit: str, supersedes: tuple[Supersession, ...] = ()) -> ClaimOp:
    """A position told apart by the commit it was checked on — a position restates nothing."""
    return ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read="h1", supersedes=supersedes,
        content=ClaimContent(kind="code_description", check=CodeCheck(commit=commit)),
    )


async def test_a_reader_with_every_branch_merged_reads_its_entries_and_a_delta_carries_them(
    graph: Neo4jRepository,
) -> None:
    features = [f"feat/{i}" for i in range(LINES)]
    stats = await sync_branches(
        graph, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(name="main", is_default=True, is_base=True, parent_inferred=False),
            *(BranchSpec(name=name, status="merged", parent="main") for name in features),
        ],
        merges=[MergeSpec(source=name, target="main") for name in features],
    )
    assert not stats.refused, stats.refused
    entries = [f"{PID}::knowledge/note/{i}" for i in range(ENTRIES)]
    # The three fields the claim writer reads off an entry — what `knowledge.create_knowledge`
    # writes them as: `content_hash` of the body, no deletion stamp, no draft flag.
    await graph.query(
        "UNWIND $fqns AS fqn MERGE (k:KnowledgeEntry {fqn: fqn}) "
        "SET k:Entity, k.project_id = $pid, k.content_hash = 'h1'",
        fqns=entries, pid=PID,
    )

    half = ENTRIES // 2
    started = time.monotonic()
    old = await apply_claim_delta(
        graph, line=ReviewLine(PID, REPO, "main"),
        ops=[_add(entry, f"old {i}") for i, entry in enumerate(entries[half:])],
    )
    first_delta_s = time.monotonic() - started
    assert (len(old.applied), old.refused, old.mismatched) == (half, [], [])

    replaced = {applied.entry_fqn: applied.claim_fqn for applied in old.applied}
    started = time.monotonic()
    new = await apply_claim_delta(
        graph, line=ReviewLine(PID, REPO, "main"),
        ops=[
            _add(entry, f"new {i}", (Supersession(replaced[entries[half + i]], "c2"),))
            for i, entry in enumerate(entries[:half])
        ],
    )
    second_delta_s = time.monotonic() - started
    assert (len(new.applied), new.refused, new.mismatched) == (half, [], [])

    started = time.monotonic()
    seen = await claims_for_reader(
        graph, project_id=PID, repo_id=REPO, branch="main", entry_fqns=entries,
    )
    read_s = time.monotonic() - started

    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nlines {LINES + 1}, entries {ENTRIES}: delta of {half} adds {first_delta_s:.1f} s, "
        f"delta of {half} replacing adds {second_delta_s:.1f} s, read {read_s:.1f} s",
    )
    assert [seen[e].standing for e in entries[:half]] == ["current"] * half
    assert [seen[e].standing for e in entries[half:]] == ["superseded"] * half
    assert read_s < READ_BOUND_S, f"a read of {ENTRIES} entries over {LINES} lines took {read_s:.1f} s"
    assert max(first_delta_s, second_delta_s) < DELTA_BOUND_S, (
        f"a delta of {half} operations took {max(first_delta_s, second_delta_s):.1f} s"
    )
