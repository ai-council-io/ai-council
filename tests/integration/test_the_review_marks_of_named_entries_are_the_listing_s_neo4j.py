"""The review marks of the entries a screen names are the marks the Knowledge listing carries (KR-47).

Three screens name knowledge entries by title from answers that know nothing of review — "Most-read
knowledge" (telemetry), "Requirements" (requirement coverage), a ticket's "Distilled knowledge". They
ask `claim_delivery.entry_claims` for the positions of the addresses they show, in one request, and
draw the listing's badges from the answer. So the answer must be the listing's `claim`, entry for
entry, on the same line: the known answer here is the listing itself, read in the same world —
`knowledge.listing.list_knowledge` and `with_claims`, as `GraphServiceImpl.list_knowledge` composes them.

WHAT TURNS THESE RED: an answer narrowed to the three `MARKS` (the instrument `entry_marks` reads), so
"checked on other code" or a dispute never reaches a badge; a claim for an entry the reader may not
see (another project's, a deleted one, somebody else's draft); a reader's line not passed on; a
statement per address.

The volume is ten times the most entries one of those screens names (`REVIEW_CLAIMS_ASKED_LARGEST`).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import visibility
from graph_service.domain.branches import BranchSpec, sync_branches
from graph_service.domain.claim_delivery import ClaimsAsked, entry_claims, with_claims
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claims import ClaimContent, ClaimOp, CodeCheck, Supersession, apply_claim_delta
from graph_service.domain.knowledge import listing as knowledge_listing
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, REVIEW_CLAIMS_ASKED_LARGEST

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "47474747-3434-5656-7878-909090909090"
OTHER = "74747474-3434-5656-7878-909090909090"
REPO = "abababab-cdcd-efef-0101-474747474747"
ME = "user-me"
ASKED = HEADROOM * REVIEW_CLAIMS_ASKED_LARGEST

#: Seconds for the whole read at ten times the profile. A deadline: a statement per address misses it.
CLAIMS_BOUND_S = 30

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42")]


def _reader(branch: str) -> visibility.ReaderLine:
    return visibility.ReaderLine(branch=branch, repo_id=REPO)


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _fqn(name: str, project: str = PID) -> str:
    return f"{project}::knowledge/note/{name}"


def _content(
    kind: str, *, diverges: str = "", divergence: str = "", fingerprints: dict[str, str] | None = None,
) -> ClaimContent:
    # The code checked was committed a day AFTER the entry was written: a description it contradicts
    # is outdated (R-KR-13), a decision it departs from diverges (R-KR-14).
    return ClaimContent(
        kind=kind,  # type: ignore[arg-type]
        check=CodeCheck(commit="c1", fingerprints=fingerprints or {}),
        diverges_since=diverges, divergence=divergence,
        code_committed_at="2026-10-02T00:00:00+00:00", written_at="2026-10-01T00:00:00+00:00",
    )


async def _line(graph: Neo4jRepository, project: str = PID) -> None:
    stats = await sync_branches(
        graph, project_id=project, repo_id=REPO,
        branches=[BranchSpec(name="main", is_default=True, is_base=True, parent_inferred=False)],
        merges=[],
    )
    assert not stats.refused, stats.refused


async def _entries(graph: Neo4jRepository, names: list[str], project: str = PID, **props: str) -> None:
    await graph._ensure_label_index("KnowledgeEntry")  # noqa: SLF001 — what the write path creates
    sets = "".join(f", k.{key} = ${key}" for key in props)
    await graph.query(
        "UNWIND $fqns AS fqn MERGE (k:KnowledgeEntry {fqn: fqn}) "
        "SET k:Entity, k.project_id = $pid, k.content_hash = 'h1', k.type = 'note', "
        "    k.created_at = '2026-10-01T00:00:00+00:00', k.updated_at = '2026-10-01T00:00:00+00:00', "
        f"    k.title = 'title of ' + fqn{sets}",
        fqns=[_fqn(n, project) for n in names], pid=project, **props,
    )


async def _apply(graph: Neo4jRepository, ops: list[ClaimOp], project: str = PID) -> dict[str, str]:
    outcome = await apply_claim_delta(graph, line=ReviewLine(project, REPO, "main"), ops=ops)
    assert (len(outcome.applied), outcome.refused, outcome.mismatched) == (len(ops), [], [])
    return {applied.entry_fqn: applied.claim_fqn for applied in outcome.applied}


def _op(name: str, content: ClaimContent, project: str = PID, supersedes: tuple[Supersession, ...] = ()) -> ClaimOp:
    return ClaimOp(
        op="add", entry_fqn=_fqn(name, project), entry_hash_read="h1", content=content, supersedes=supersedes,
    )


async def _listing_claims(graph: Neo4jRepository) -> dict[str, dict[str, Any]]:
    """The known answer: what the Knowledge page's listing carries under `claim`, on the same line."""
    listed = await knowledge_listing.list_knowledge(
        graph, PID, caller_user_id=ME, limit=0, line=visibility.ReaderLine(branch="main", repo_id=REPO),
    )
    entries = await with_claims(
        graph, listed["entries"], project_id=PID, line=_reader("main"), apply_branch_scope=True, keep_archived=True,
    )
    return {str(e["fqn"]): e["claim"] for e in entries if "claim" in e}


async def test_the_answer_is_the_listing_s_claim_of_every_entry_the_reader_may_see(graph: Neo4jRepository) -> None:
    await _line(graph)
    await _line(graph, OTHER)
    await _entries(graph, [
        "outdated", "diverges", "replaced", "replacer", "verified", "other-code", "measured", "their-draft",
        "own-draft", "deleted", "no-position",
    ])
    await _entries(graph, ["foreign"], project=OTHER)
    stale = _content("code_description", diverges="c2", divergence="the cache is keyed by tenant now")
    claims = await _apply(graph, [
        _op("outdated", stale),
        _op("diverges", _content("decision", diverges="c3", divergence="the gateway retries writes")),
        _op("replaced", _content("code_description")),
        _op("verified", _content("code_description")),
        # Verified at c1 on a symbol whose fingerprint on the line is unknown: held on other code — a
        # badge the listing draws and the three marks of `entry_marks` do not hold.
        _op("other-code", _content("code_description", fingerprints={"pkg.mod.fn": "fp-at-c1"})),
        _op("measured", ClaimContent(kind="measurement", check=CodeCheck(commit="c1"), measured_at="2026-10-01")),
        _op("their-draft", stale),
        _op("own-draft", stale),
        _op("deleted", stale),
    ])
    await _apply(graph, [_op("replacer", _content("code_description"), supersedes=(
        Supersession(claims[_fqn("replaced")], "c4"),
    ))])
    await _apply(graph, [_op("foreign", stale, project=OTHER)], project=OTHER)
    await _entries(graph, ["deleted"], deleted_at="2026-10-05T00:00:00+00:00")
    await _entries(graph, ["their-draft"], is_draft="true", draft_owner_id="someone-else")
    await _entries(graph, ["own-draft"], is_draft="true", draft_owner_id=ME)

    known = await _listing_claims(graph)
    asked = [
        _fqn("no-position"), _fqn("verified"), _fqn("their-draft"), _fqn("replaced"), _fqn("deleted"),
        _fqn("measured"), _fqn("outdated"), _fqn("replacer"), _fqn("own-draft"), _fqn("diverges"),
        _fqn("other-code"), _fqn("foreign", OTHER), _fqn("gone-for-good"),
    ]
    read = await entry_claims(graph, ClaimsAsked(
            project_id=PID, line=_reader("main"), apply_branch_scope=True, entry_fqns=asked, caller_user_id=ME,
        ))

    assert _fqn("outdated") in known and _fqn("other-code") in known, "control: the listing carries both"
    assert known[_fqn("other-code")]["label"]["kind"] not in {"outdated", "code_diverges", "superseded"}, (
        "control: the world holds a claim the three marks of `entry_marks` would drop"
    )
    assert read.claims == {fqn: known[fqn] for fqn in asked if fqn in known}, (
        "the answer is the listing's claim of every named entry that carries one — the same dictionaries"
    )
    assert _fqn("no-position") not in read.claims, "an entry without a position on the line carries none"
    assert _fqn("foreign", OTHER) not in read.claims, "another project's entry is not this reader's"
    assert _fqn("their-draft") not in read.claims and _fqn("deleted") not in read.claims
    assert read.visible == 9, "seen: not somebody else's draft, not the deleted, the foreign or the absent"


async def test_a_reader_on_every_branch_is_given_no_position(graph: Neo4jRepository) -> None:
    """Every line at once has no nearest line, so no position answers it — and none is invented."""
    await _line(graph)
    await _entries(graph, ["outdated"])
    await _apply(graph, [_op("outdated", _content("code_description", diverges="c2", divergence="x"))])

    everywhere = await entry_claims(graph, ClaimsAsked(
            project_id=PID, line=_reader("*"), apply_branch_scope=True, entry_fqns=[_fqn("outdated")],
            caller_user_id=ME,
        ))
    on_main = await entry_claims(graph, ClaimsAsked(
            project_id=PID, line=_reader("main"), apply_branch_scope=True,
            entry_fqns=[_fqn("outdated")], caller_user_id=ME,
        ))

    assert (everywhere.visible, everywhere.claims) == (1, {})
    assert on_main.claims[_fqn("outdated")]["label"]["kind"] == "outdated", "control: on its own line it is marked"


async def test_ten_times_the_most_a_screen_names_is_a_fixed_number_of_statements(graph: Neo4jRepository) -> None:
    """A third marked outdated, a third verified, a third with no position at all."""
    await _line(graph)
    names = [f"e{i}" for i in range(ASKED)]
    await _entries(graph, names)
    marked = [n for i, n in enumerate(names) if i % 3 == 0]
    verified = [n for i, n in enumerate(names) if i % 3 == 1]
    await _apply(graph, [
        *(_op(n, _content("code_description", diverges="c2", divergence=f"{n} moved")) for n in marked),
        *(_op(n, _content("code_description")) for n in verified),
    ])
    statements: list[str] = []
    asked = graph.query

    async def counted(cypher: str, **params: object) -> list[dict[str, object]]:
        statements.append(cypher)
        return await asked(cypher, **params)

    graph.query = counted  # type: ignore[method-assign]
    await entry_claims(graph, ClaimsAsked(
        project_id=PID, line=_reader("main"), apply_branch_scope=True,
        entry_fqns=[_fqn(n) for n in names[:3]], caller_user_id=ME,
    ))
    few = len(statements)
    statements.clear()
    started = time.monotonic()
    read = await asyncio.wait_for(
        entry_claims(graph, ClaimsAsked(
            project_id=PID, line=_reader("main"), apply_branch_scope=True,
            entry_fqns=[_fqn(n) for n in names], caller_user_id=ME,
        )),
        timeout=CLAIMS_BOUND_S,
    )
    took = time.monotonic() - started
    graph.query = asked  # type: ignore[method-assign]
    print(f"\nasked {ASKED}: claims {took:.2f} s in {len(statements)} statement(s)")  # noqa: T201

    assert len(statements) == few, f"{few} statements for three addresses, {len(statements)} for {ASKED}"
    assert read.visible == ASKED
    assert sorted(read.claims) == sorted(_fqn(n) for n in [*marked, *verified])
    assert all(
        read.claims[_fqn(n)]["label"]["divergence"] == f"{n} moved" for n in marked
    ), "each address carries its own position, not a neighbour's"
