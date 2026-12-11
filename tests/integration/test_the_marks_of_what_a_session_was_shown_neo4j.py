"""Which of the entries a session was shown review has marked, as its reader's line is told now (KC-4.1).

`claim_delivery.entry_marks` is how the KC-4.1 decision is re-measured: of the entries a session's
main agent was shown whole, which carry a mark a delivery would print beside them now —
«outdated», «code diverges» or «replaced by», from review or from an author's declaration — and in
the words review or the author left. It reads review's marks through `delivered_claims` and the
declarations through `KNOWLEDGE_CONTRADICTIONS_PROJECTION`, the delivery's own roads, so the check
can neither tell a reader something the delivery would not nor stay silent where it speaks.

WHAT TURNS THESE RED: asking every entry instead of the visible ones (a draft of somebody else's, a
deleted entry); keeping a label that is not a mark (verified, measured); dropping the earlier-text
flag or what replaced an entry; missing a declared supersession, or taking the replacing side of one
for the replaced; answering out of the asked order; a statement per entry.

The volume is the most entries one session was shown whole (`WHOLE_SHOWN_TO_ONE_SESSION`, ×10).
The lines a reader draws from are not multiplied here: `delivered_claims` walks them once per call,
and `test_delivery_at_ten_times_the_largest_volume_neo4j.py` holds that walk at ten times huge-crm.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import visibility
from graph_service.domain.branches import BranchSpec, branch_fqn, sync_branches
from graph_service.domain.claim_delivery import MARKS, entry_marks
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claims import ClaimContent, ClaimOp, CodeCheck, Supersession, apply_claim_delta
from graph_service.domain.supersessions import declare_supersession
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, WHOLE_SHOWN_TO_ONE_SESSION

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "12121212-3434-5656-7878-909090909090"
REPO = "abababab-cdcd-efef-0101-232323232323"
ME = "user-me"
SHOWN = HEADROOM * WHOLE_SHOWN_TO_ONE_SESSION

#: Seconds for the whole read at ten times the profile. A deadline: a statement per entry misses it.
MARKS_BOUND_S = 30

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42", "R-KR-28")]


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


def _fqn(name: str) -> str:
    return f"{PID}::knowledge/note/{name}"


def _content(kind: str, *, diverges: str = "", divergence: str = "") -> ClaimContent:
    # The code checked was committed a day AFTER the entry was written: a description it contradicts
    # is outdated (R-KR-13), a decision it departs from diverges (R-KR-14).
    return ClaimContent(
        kind=kind,  # type: ignore[arg-type]
        check=CodeCheck(commit="c1", fingerprints={}),
        diverges_since=diverges, divergence=divergence,
        code_committed_at="2026-10-02T00:00:00+00:00", written_at="2026-10-01T00:00:00+00:00",
    )


async def _line(graph: Neo4jRepository) -> None:
    stats = await sync_branches(
        graph, project_id=PID, repo_id=REPO,
        branches=[BranchSpec(name="main", is_default=True, is_base=True, parent_inferred=False)],
        merges=[],
    )
    assert not stats.refused, stats.refused


async def _entries(graph: Neo4jRepository, names: list[str], **props: str) -> None:
    """Entries anchored on ``main``, as the write path anchors every entry: a reader's line names an entry another
    one's declaration points at only if it sees that entry (BR-4.4d-4), and no narrowed reader sees one bound to no
    line."""
    await graph._ensure_label_index("KnowledgeEntry")  # noqa: SLF001 — what the write path creates
    sets = "".join(f", k.{key} = ${key}" for key in props)
    await graph.query(
        "UNWIND $fqns AS fqn MERGE (k:KnowledgeEntry {fqn: fqn}) "
        "SET k:Entity, k.project_id = $pid, k.content_hash = 'h1', k.type = 'note', "
        f"    k.title = 'title of ' + fqn{sets} "
        "WITH k MATCH (b:Branch {fqn: $main}) "
        "MERGE (k)-[:ANCHORED_IN {anchor_state: 'anchored', incarnation: '1'}]->(b)",
        fqns=[_fqn(n) for n in names], pid=PID, main=branch_fqn(PID, REPO, "main"), **props,
    )


async def _apply(graph: Neo4jRepository, ops: list[ClaimOp]) -> dict[str, str]:
    outcome = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=ops)
    assert (len(outcome.applied), outcome.refused, outcome.mismatched) == (len(ops), [], [])
    return {applied.entry_fqn: applied.claim_fqn for applied in outcome.applied}


def _op(name: str, content: ClaimContent, supersedes: tuple[Supersession, ...] = ()) -> ClaimOp:
    return ClaimOp(op="add", entry_fqn=_fqn(name), entry_hash_read="h1", content=content, supersedes=supersedes)


async def test_only_what_review_marked_and_the_reader_may_see_comes_back_in_the_asked_order(
    graph: Neo4jRepository,
) -> None:
    await _line(graph)
    await _entries(graph, [
        "outdated", "diverges", "replaced", "replacer", "verified", "edited", "measured", "their-draft",
        "own-draft", "deleted", "no-position", "declared-old", "declared-new", "both",
    ])
    stale = _content("code_description", diverges="c2", divergence="the cache is keyed by tenant now")
    claims = await _apply(graph, [
        _op("outdated", stale),
        _op("diverges", _content("decision", diverges="c3", divergence="the gateway retries writes")),
        _op("replaced", _content("code_description")),
        _op("verified", _content("code_description")),
        _op("edited", stale),
        _op("measured", ClaimContent(kind="measurement", check=CodeCheck(commit="c1"), measured_at="2026-10-01")),
        _op("their-draft", stale),
        _op("own-draft", stale),
        _op("deleted", stale),
    ])
    replaces = (Supersession(claims[_fqn("replaced")], "c4"),)
    await _apply(graph, [_op("replacer", _content("code_description"), replaces)])
    # Marked, and then the entry was edited: the mark is about the text the reader may have been shown.
    await graph.query("MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.content_hash = 'h2'", fqn=_fqn("edited"))
    # Marked, and then deleted. The drafts are flagged after the marks only because review gives a draft
    # no position: what is held here is the predicate the read applies, whatever holds a mark.
    await _entries(graph, ["deleted"], deleted_at="2026-10-05T00:00:00+00:00")
    await _entries(graph, ["their-draft"], is_draft="true", draft_owner_id="someone-else")
    await _entries(graph, ["own-draft"], is_draft="true", draft_owner_id=ME)
    # An author's word, written by the writer `supersede_knowledge` reaches: no review was needed.
    await declare_supersession(graph, PID, _fqn("declared-old"), _fqn("declared-new"),
                               "the retry moved into the client", "2026-10-03T00:00:00+00:00")
    # Review marked it AND an author declared it replaced: one mark, both kept.
    await _apply(graph, [_op("both", stale)])
    await declare_supersession(graph, PID, _fqn("both"), _fqn("declared-new"),
                               "folded into the newer note", "2026-10-03T00:00:00+00:00")

    asked = [
        "no-position", "edited", "verified", "their-draft", "replaced", "deleted", "measured",
        "outdated", "replacer", "own-draft", "diverges", "declared-new", "declared-old", "both",
    ]
    read = await entry_marks(
        graph, project_id=PID, line=_reader("main"), apply_branch_scope=True, entry_fqns=[_fqn(n) for n in asked],
        caller_user_id=ME,
    )

    assert read.visible == len(asked) - 2, "a draft of somebody else's and a deleted entry are not the reader's"
    marked = ("edited", "replaced", "outdated", "own-draft", "diverges", "declared-old", "both")
    assert [m.entry_fqn for m in read.marks] == [_fqn(n) for n in marked], (
        "only marks, only what the reader may see, in the order asked"
    )
    by = {m.entry_fqn: m for m in read.marks}
    assert {m.mark for m in read.marks} <= set(MARKS)
    outdated = by[_fqn("outdated")]
    assert (outdated.mark, outdated.commit) == ("outdated", "c2")
    assert outdated.divergence == "the cache is keyed by tenant now"
    assert outdated.title == f"title of {_fqn('outdated')}"
    assert outdated.of_earlier_text is False
    assert by[_fqn("edited")].of_earlier_text is True, "a mark set on an earlier text must say so"
    diverges = by[_fqn("diverges")]
    assert (diverges.mark, diverges.commit) == ("code_diverges", "c3")
    assert diverges.divergence == "the gateway retries writes"
    replaced = by[_fqn("replaced")]
    assert replaced.mark == "superseded"
    assert [(r.fqn, r.title) for r in replaced.replaced_by] == [(_fqn("replacer"), f"title of {_fqn('replacer')}")]
    assert replaced.declared_replaced_by == ()
    declared = by[_fqn("declared-old")]
    assert (declared.mark, declared.commit, declared.replaced_by) == ("superseded", "", ())
    assert [(r.fqn, r.title, r.reason) for r in declared.declared_replaced_by] == [
        (_fqn("declared-new"), f"title of {_fqn('declared-new')}", "the retry moved into the client"),
    ], "a declared supersession is a mark the delivery prints — the check must name it"
    both = by[_fqn("both")]
    assert both.mark == "outdated", "review's mark stays the mark; the declaration rides beside it"
    assert [r.reason for r in both.declared_replaced_by] == ["folded into the newer note"]
    assert _fqn("declared-new") not in by, "the replacing side of a declaration is not marked"


async def test_a_reader_asking_for_every_branch_is_told_no_mark(graph: Neo4jRepository) -> None:
    """Every line at once has no nearest line, so no position answers it — and none is invented."""
    await _line(graph)
    await _entries(graph, ["outdated"])
    await _apply(graph, [_op("outdated", _content("code_description", diverges="c2", divergence="x"))])

    everywhere = await entry_marks(
        graph, project_id=PID, line=_reader("*"), apply_branch_scope=True,
        entry_fqns=[_fqn("outdated")], caller_user_id=ME,
    )
    on_main = await entry_marks(
        graph, project_id=PID, line=_reader("main"), apply_branch_scope=True,
        entry_fqns=[_fqn("outdated")], caller_user_id=ME,
    )

    assert (everywhere.visible, everywhere.marks) == (1, [])
    assert [m.mark for m in on_main.marks] == ["outdated"], "control: the same entry on its own line is marked"


async def test_ten_times_the_most_a_session_was_shown_is_a_fixed_number_of_statements(graph: Neo4jRepository) -> None:
    """A third marked outdated, a third verified, a third with no position at all."""
    await _line(graph)
    names = [f"e{i}" for i in range(SHOWN)]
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
    await entry_marks(
        graph, project_id=PID, line=_reader("main"), apply_branch_scope=True, entry_fqns=[_fqn(n) for n in names[:3]],
        caller_user_id=ME,
    )
    few = len(statements)
    statements.clear()
    started = time.monotonic()
    read = await asyncio.wait_for(
        entry_marks(
            graph, project_id=PID, line=_reader("main"), apply_branch_scope=True, entry_fqns=[_fqn(n) for n in names],
            caller_user_id=ME,
        ),
        timeout=MARKS_BOUND_S,
    )
    took = time.monotonic() - started
    graph.query = asked  # type: ignore[method-assign]
    print(f"\nshown {SHOWN}: marks {took:.2f} s in {len(statements)} statement(s)")  # noqa: T201

    assert len(statements) == few, f"{few} statements for three entries, {len(statements)} for {SHOWN}"
    assert read.visible == SHOWN
    assert [m.entry_fqn for m in read.marks] == [_fqn(n) for n in marked]
    assert all(m.divergence == f"{m.entry_fqn.rsplit('/', 1)[1]} moved" for m in read.marks)
