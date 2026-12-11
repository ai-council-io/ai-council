"""Reasons for knowledge review found by mechanics, against a real Neo4j (KC-2.20, ADR-195; R-KR-01..03,
R-KR-43): a new or edited entry is compared with its nearest neighbours on its line, and the code an
entry was written on is kept so that a later move of that code asks about it.

WHAT TURNS THESE RED: a pair request set aside by a request about another subject (another pair of the
same entry, or a code task); a newer state of the same pair left pending beside the older one; no
position for the code an entry was written on, or one written where the line's code is unknown or for
history; a move of that code raising nothing, a move of other code raising a task; a reviewed position
rewritten by the baseline; an edit forgetting the code its old text named; a pair task asking about the
older of its two entries — the reviewer is told it is the newer — whether a caller gave it so or a pass
listed the older one first, and a pending one asked that way left standing; an entry whose text predates
the first comparing pass compared aloud when it reaches its line later, or an entry edited since not
compared (KR-23).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.telemetry.identifiers import safe_identifier
from graph_service.domain.anchors import BranchAnchor, anchor_entry, complete_pending_anchors
from graph_service.domain.branches import record_merge, set_branch_parent, set_overlay_watermark, upsert_branch
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_pairs import (
    PairAsk,
    entries_to_pair,
    raise_pair_candidates,
)
from graph_service.domain.claim_review_queue import knowledge_review_health
from graph_service.domain.claim_reviews import (
    CAUSE_BORROWED_NOT_A_CHANGE,
    DEFAULT_QUIET_WINDOW,
    REASON_BORROWED,
    REASON_CODE_CHANGED,
    REASON_SIMILAR_ENTRY,
    PairSpec,
    Reading,
    RequestSpec,
    SweepReport,
    _raise,
    raise_pair_reviews,
    sweep_claim_reviews,
)
from graph_service.domain.claims import ClaimContent, ClaimOp, CodeCheck, apply_claim_delta
from graph_service.domain.provenance import PROVENANCE_SOURCE, SOURCE_DISTILL
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "20202020-2020-2020-2020-202020202020"
REPO = "21212121-2121-2121-2121-212121212121"
MAIN = f"{PID}::branch/{REPO}/main"
FEAT = f"{PID}::branch/{REPO}/feat"
T0 = datetime(2026, 10, 7, 12, 0, tzinfo=UTC)
F, G = "python_function/m.f", "python_function/m.g"

pytestmark = [
    pytest.mark.integration, pytest.mark.asyncio,
    pytest.mark.requirement("R-KR-01", "R-KR-05", "R-KR-43"),
]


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
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
            )
            await repo.query("MATCH (b:Branch {fqn: $b}) SET b.tip_sha = 'c1'", b=MAIN)
            await repo.upsert_node("File", f"{PID}::file/ai-council/m.py", {
                "project_id": PID, "path": "ai-council/m.py", "name": "m.py",
            })
            await _function(repo, F, "fp-f1")
            await _function(repo, G, "fp-g1")
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _function(repo: Neo4jRepository, identity: str, fingerprint: str) -> None:
    await repo.upsert_node("Function", f"{PID}::{identity}", {
        "project_id": PID, "name": identity.rsplit(".", 1)[-1], "file_path": "ai-council/m.py",
        "ast_fingerprint": fingerprint,
    })


async def _entry(
    repo: Neo4jRepository, name: str, *, content_hash: str = "h1", content: str = "", **props: Any,  # noqa: ANN401
) -> str:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node(
        "KnowledgeEntry", fqn,
        {"project_id": PID, "title": name, "content_hash": content_hash, "content": content, **props},
    )
    return fqn


async def _anchored(
    repo: Neo4jRepository, name: str, content: str, *, branch: str = "main", **props: Any,  # noqa: ANN401
) -> str:
    """An entry written on ``branch`` — anchored there the way `store_knowledge` anchors one."""
    fqn = await _entry(repo, name, content=content, **props)
    await anchor_entry(repo, project_id=PID, entry_fqn=fqn,
                       anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="c1")])
    return fqn


async def _sweep(repo: Neo4jRepository) -> SweepReport:
    return await sweep_claim_reviews(repo, project_id=PID, quiet_window=timedelta(0))


async def _position(repo: Neo4jRepository, entry: str, line: str = MAIN) -> dict[str, Any] | None:
    rows = await repo.query(
        "MATCH (:KnowledgeEntry {fqn: $e})-[:HAS_CLAIM]->(c:KnowledgeClaim)-[:CLAIMED_ON]->(:Branch {fqn: $b}) "
        "RETURN properties(c) AS c", e=entry, b=line,
    )
    return dict(rows[0]["c"]) if rows else None


async def _pending(repo: Neo4jRepository) -> list[tuple[str, str]]:
    """Each pending request as (task, the other entry's name — "" for a code task)."""
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid, status: 'pending'}) "
        "RETURN r.task AS task, coalesce(r.other_entry_fqn, '') AS other ORDER BY task, other",
        pid=PID,
    )
    return [(str(row["task"]), str(row["other"]).rsplit("/", 1)[-1]) for row in rows]


async def _pair(repo: Neo4jRepository, new: str, other: str, *, other_hash: str = "h1") -> Any:  # noqa: ANN401
    return await raise_pair_reviews(
        repo, project_id=PID, line={"fqn": MAIN, "incarnation": "1"}, now=T0,
        pairs=[PairSpec(entry_fqn=new, entry_hash="h1", other_entry_fqn=other, other_entry_hash=other_hash)],
    )


class TestARequestIsSetAsideOnlyByANewerStateOfItsOwnSubject:
    """A newer state of the same entry on the same line obsoletes the older request (R-KR-05) — but
    the subject of a pair request is the PAIR: an entry compared with three neighbours is three
    questions, and a code task about the same entry is a fourth."""

    async def test_two_neighbours_of_one_entry_are_two_requests(self, graph: Neo4jRepository) -> None:
        new, a, b = [await _entry(graph, n) for n in ("new", "a", "b")]

        await _pair(graph, new, a)
        await _pair(graph, new, b)

        assert await _pending(graph) == [("pair", "a"), ("pair", "b")]

    async def test_a_code_task_and_a_pair_about_one_entry_both_stand(self, graph: Neo4jRepository) -> None:
        new, a = await _entry(graph, "new"), await _entry(graph, "a")
        await _pair(graph, new, a)

        await _raise(graph, PID, [RequestSpec(
            entry_fqn=new, line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature="sig-1",
            reasons=(REASON_CODE_CHANGED,), not_before="",
        )], T0.isoformat())

        assert await _pending(graph) == [("code", ""), ("pair", "a")]

    async def test_an_edit_of_the_other_entry_sets_the_older_pair_request_aside(
        self, graph: Neo4jRepository,
    ) -> None:
        """Control: the subject's own newer state still obsoletes the older one."""
        new, a = await _entry(graph, "new"), await _entry(graph, "a")
        await _pair(graph, new, a)

        await _pair(graph, new, a, other_hash="h2")

        assert await _pending(graph) == [("pair", "a")]
        rows = await graph.query(
            "MATCH (r:ClaimReviewRequest {project_id: $pid, status: 'obsolete'}) RETURN count(r) AS n", pid=PID,
        )
        assert rows[0]["n"] == 1


@pytest.mark.requirement("R-KR-02", "R-KR-03")
class TestTheCodeAnEntryWasWrittenOn:
    """Detection 0 (KC-2.20): an entry's first position on its line is the code it refers to there.
    It raises nothing — a save is no reason — and a later move of that code raises a code task."""

    async def test_a_new_entry_gets_the_code_it_names_and_no_request(self, graph: Neo4jRepository) -> None:
        entry = await _anchored(graph, "e", "`f` sums the batch.")

        report = await _sweep(graph)

        position = await _position(graph, entry)
        assert position is not None and position["kind"] == "" and position["review_run"] == ""
        assert position["verified_commit"] == "c1"
        assert position["verified_fingerprints"] == '{"python_function/m.f": "fp-f1"}'
        assert (report.baselined, report.raised) == (1, 0)

    async def test_the_named_code_moving_raises_one_code_task(self, graph: Neo4jRepository) -> None:
        entry = await _anchored(graph, "e", "`f` sums the batch.")
        await _sweep(graph)
        await _function(graph, F, "fp-f2")

        report = await _sweep(graph)

        assert report.found == {REASON_CODE_CHANGED: 1}
        assert await _pending(graph) == [("code", "")]
        rows = await graph.query("MATCH (r:ClaimReviewRequest {status: 'pending'}) RETURN r.entry_fqn AS e")
        assert rows[0]["e"] == entry

    async def test_other_code_moving_raises_nothing(self, graph: Neo4jRepository) -> None:
        """Control: the move has to be of what the entry refers to."""
        await _anchored(graph, "e", "`f` sums the batch.")
        await _sweep(graph)
        await _function(graph, G, "fp-g2")

        report = await _sweep(graph)

        assert (report.found, await _pending(graph)) == ({}, [])

    async def test_an_anchored_function_counts_like_a_named_one(self, graph: Neo4jRepository) -> None:
        entry = await _anchored(graph, "e", "No names in this text.")
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $e}), (g:Function {fqn: $g}) MERGE (k)-[:DOCUMENTS]->(g)",
            e=entry, g=f"{PID}::{G}",
        )
        await _sweep(graph)
        await _function(graph, G, "fp-g2")

        assert (await _sweep(graph)).found == {REASON_CODE_CHANGED: 1}

    @pytest.mark.parametrize(
        "props",
        [{"type": "changelog"}, {PROVENANCE_SOURCE: SOURCE_DISTILL}],
        ids=["a-changelog", "ticket-history"],
    )
    async def test_history_gets_no_position(self, graph: Neo4jRepository, props: dict[str, str]) -> None:
        entry = await _anchored(graph, "e", "`f` sums the batch.", **props)
        await _sweep(graph)
        await _function(graph, F, "fp-f2")

        report = await _sweep(graph)

        assert (await _position(graph, entry), report.found) == (None, {})

    async def test_a_branch_whose_code_is_unknown_gets_no_position_until_its_overlay_is_built(
        self, graph: Neo4jRepository,
    ) -> None:
        await upsert_branch(graph, project_id=PID, repo_id=REPO, name="feat")
        entry = await _anchored(graph, "e", "`f` sums the batch.", branch="feat")

        await _sweep(graph)
        assert await _position(graph, entry, FEAT) is None, "no overlay: the branch's code is not in the graph"

        await set_overlay_watermark(graph, project_id=PID, repo_id=REPO, name="feat", sha="s1")
        await _sweep(graph)
        position = await _position(graph, entry, FEAT)
        assert position is not None and position["verified_commit"] == "s1"

    async def test_a_reviewed_position_is_not_rewritten(self, graph: Neo4jRepository) -> None:
        entry = await _anchored(graph, "e", "`f` sums the batch.")
        outcome = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1",
            content=ClaimContent(kind="code_description", check=CodeCheck(commit="c0", fingerprints={F: "fp-f0"})),
        )])
        assert not outcome.refused
        before = await _position(graph, entry)

        report = await _sweep(graph)

        after = await _position(graph, entry)
        assert before is not None and after is not None
        assert (after["state_hash"], report.baselined, report.baselines_retaken) == (before["state_hash"], 0, 0)

    async def test_an_edit_keeps_what_the_old_text_named_and_takes_what_the_new_one_adds(
        self, graph: Neo4jRepository,
    ) -> None:
        """The symbol named before keeps the fingerprint it was written on — a move between the write
        and the edit is still a move — and a symbol named for the first time is measured from now."""
        entry = await _anchored(graph, "e", "`f` sums the batch.")
        await _sweep(graph)
        await _function(graph, F, "fp-f2")
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $e}) SET k.content = '`f` sums the batch, `g` logs it.', "
            "k.content_hash = 'h2'", e=entry,
        )

        report = await _sweep(graph)

        position = await _position(graph, entry)
        assert position is not None and position["entry_hash"] == "h2"
        assert position["verified_fingerprints"] == '{"python_function/m.f": "fp-f1", "python_function/m.g": "fp-g1"}'
        assert report.baselines_retaken == 1
        assert report.found == {REASON_CODE_CHANGED: 1}, "f moved after the entry was written"


async def _listed(repo: Neo4jRepository) -> list[tuple[str, str]]:
    items, _ = await entries_to_pair(repo, project_id=PID, quiet_window=timedelta(0))
    return sorted((i.entry_fqn.rsplit("/", 1)[-1], i.line_fqn.rsplit("/", 1)[-1]) for i in items)


async def _ask(repo: Neo4jRepository, entry: str, *candidates: tuple[str, float], line: str = MAIN) -> Any:  # noqa: ANN401
    rows = await repo.query("MATCH (k:KnowledgeEntry {fqn: $e}) RETURN k.content_hash AS h", e=entry)
    return await raise_pair_candidates(
        repo, project_id=PID, quiet_window=timedelta(0),
        asks=[PairAsk(entry_fqn=entry, line_fqn=line, entry_hash=str(rows[0]["h"]), candidates=candidates)],
    )


async def _pairs(repo: Neo4jRepository) -> list[tuple[str, str]]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid, task: 'pair'}) WHERE r.status = 'pending' "
        "RETURN r.entry_fqn AS e, r.other_entry_fqn AS o", pid=PID,
    )
    return sorted((str(r["e"]).rsplit("/", 1)[-1], str(r["o"]).rsplit("/", 1)[-1]) for r in rows)


@pytest.mark.requirement("R-KR-01", "R-KR-03", "R-KR-43")
class TestANewEntryIsComparedWithItsNeighbours:
    async def test_the_old_base_is_marked_compared_on_the_first_pass_and_never_listed(
        self, graph: Neo4jRepository,
    ) -> None:
        await _anchored(graph, "old", "an old note")
        assert await _listed(graph) == [], "nothing is listed before a pass has marked the old base"

        report = await _sweep(graph)

        assert (report.pairs_initialised, await _listed(graph)) == (1, [])
        assert (await _sweep(graph)).pairs_initialised == 0, "the old base is marked once"

    async def test_an_entry_written_after_is_listed_and_once_compared_is_not(self, graph: Neo4jRepository) -> None:
        old = await _anchored(graph, "old", "an old note")
        await _sweep(graph)
        new = await _anchored(graph, "new", "a new note")
        assert await _listed(graph) == [("new", "main")]

        outcome = await _ask(graph, new, (old, 0.91))

        assert (outcome.compared, outcome.raised, await _pairs(graph)) == (1, 1, [("new", "old")])
        assert await _listed(graph) == []

    async def test_an_edit_lists_the_entry_again(self, graph: Neo4jRepository) -> None:
        await _sweep(graph)
        new = await _anchored(graph, "new", "a new note")
        await _ask(graph, new)
        await graph.query("MATCH (k:KnowledgeEntry {fqn: $e}) SET k.content_hash = 'h2'", e=new)

        assert await _listed(graph) == [("new", "main")]

    async def test_the_closest_three_the_line_can_see_are_asked_about(self, graph: Neo4jRepository) -> None:
        await upsert_branch(graph, project_id=PID, repo_id=REPO, name="elsewhere")
        others = {n: await _anchored(graph, n, n) for n in ("a", "b", "c", "d")}
        hidden = await _anchored(graph, "hidden", "on a branch main does not read", branch="elsewhere")
        history = await _anchored(graph, "log", "a changelog", type="changelog")
        legacy = await _entry(graph, "legacy")  # written before branches: every reader sees it
        await _sweep(graph)
        new = await _anchored(graph, "new", "a new note")

        await _ask(
            graph, new, (hidden, 0.99), (history, 0.98), (new, 0.97), (others["a"], 0.95),
            (legacy, 0.94), (others["b"], 0.93), (others["c"], 0.92), (others["d"], 0.91),
        )

        assert await _pairs(graph) == [("new", "a"), ("new", "b"), ("new", "legacy")]

    async def test_an_entry_edited_since_it_was_listed_is_neither_asked_about_nor_recorded(
        self, graph: Neo4jRepository,
    ) -> None:
        old = await _anchored(graph, "old", "an old note")
        await _sweep(graph)
        new = await _anchored(graph, "new", "a new note")
        [item], _ = await entries_to_pair(graph, project_id=PID, quiet_window=timedelta(0))
        await graph.query("MATCH (k:KnowledgeEntry {fqn: $e}) SET k.content_hash = 'h2'", e=new)

        outcome = await raise_pair_candidates(
            graph, project_id=PID, quiet_window=timedelta(0),
            asks=[PairAsk(entry_fqn=new, line_fqn=MAIN, entry_hash=item.entry_hash, candidates=((old, 0.9),))],
        )

        assert (outcome.moved, outcome.compared, await _pairs(graph)) == (1, 0, [])
        assert await _listed(graph) == [("new", "main")]

    async def test_two_new_entries_alike_are_one_question(self, graph: Neo4jRepository) -> None:
        await _sweep(graph)
        a = await _anchored(graph, "a", "a")
        b = await _anchored(graph, "b", "b")

        await _ask(graph, a, (b, 0.9))
        await _ask(graph, b, (a, 0.9))

        assert len(await _pairs(graph)) == 1

    async def test_an_entry_merged_in_is_compared_on_the_line_it_was_merged_into(
        self, graph: Neo4jRepository,
    ) -> None:
        await upsert_branch(graph, project_id=PID, repo_id=REPO, name="feat")
        await set_branch_parent(graph, project_id=PID, repo_id=REPO, child="feat", parent="main")
        await _sweep(graph)
        new = await _anchored(graph, "new", "a new note", branch="feat")
        await _ask(graph, new, line=FEAT)
        assert await _listed(graph) == []

        await record_merge(graph, project_id=PID, repo_id=REPO, source="feat", target="main")

        assert await _listed(graph) == [("new", "main")], "compared on feat already, not yet on main"


async def _written(repo: Neo4jRepository, entry: str, at: datetime) -> None:
    """``entry`` last edited at ``at`` — set after the node is written, which stamps the clock's now."""
    await repo.query("MATCH (k:KnowledgeEntry {fqn: $e}) SET k.updated_at = datetime($at)", e=entry, at=at.isoformat())


async def _scans(repo: Neo4jRepository, line: str = MAIN) -> dict[str, bool]:
    """Each entry compared on ``line`` at its current text, by name — and whether silently."""
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry)-[s:PAIR_SCANNED]->(:Branch {fqn: $b}) WHERE s.entry_hash = k.content_hash "
        "RETURN k.fqn AS e, s.silent AS silent", b=line,
    )
    return {str(row["e"]).rsplit("/", 1)[-1]: bool(row["silent"]) for row in rows}


async def _hash(repo: Neo4jRepository, entry: str) -> str:
    rows = await repo.query("MATCH (k:KnowledgeEntry {fqn: $e}) RETURN k.content_hash AS h", e=entry)
    return str(rows[0]["h"])


async def _pair_requests(repo: Neo4jRepository, status: str = "pending") -> list[dict[str, Any]]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid, task: 'pair', status: $status}) "
        "RETURN properties(r) AS r ORDER BY r.fqn", pid=PID, status=status,
    )
    return [dict(row["r"]) for row in rows]


@pytest.mark.requirement("R-KR-01", "R-KR-03")
class TestAnOldEntryReachingItsLineLateIsNotNews:
    """KR-23: the first comparing pass marks the line's old base compared, silently (`pairs_since`,
    KC-2.20) — the world before the first sweep is not news. An entry whose text predates that pass but
    which reaches the line only later — its anchor waited for its writer's commit (R-KR-54) — is the same
    old base, and the listing marks it the same way: no pairs about it. An entry edited since is news.

    2026-10-28 on the stand: a commit landed the anchors of 239 entries written before October, and the
    next pass compared them aloud — 636 pairs one pass, most between two entries of August."""

    async def _written_before_and_landing_after_the_first_pass(self, graph: Neo4jRepository) -> tuple[str, str]:
        entries = []
        for name, text in (("a", "items have no reorder point"), ("b", "items restock at a reorder point")):
            fqn = await _entry(graph, name, content=text)
            # No commit yet: the anchor waits for its writer's work (R-KR-54).
            await anchor_entry(
                graph, project_id=PID, entry_fqn=fqn, anchors=[BranchAnchor(repo_id=REPO, branch="main")],
            )
            await _written(graph, fqn, T0)
            entries.append(fqn)
        report = await _sweep(graph)
        assert report.pairs_initialised == 0, "an anchor waiting for its commit is not on the line yet"
        await complete_pending_anchors(graph, project_id=PID, repo_id=REPO, branch="main", commit_sha="c1")
        return entries[0], entries[1]

    async def test_old_entries_landing_after_the_first_pass_are_marked_silently_and_raise_no_pair(
        self, graph: Neo4jRepository,
    ) -> None:
        await self._written_before_and_landing_after_the_first_pass(graph)

        assert await _listed(graph) == [], "an old text reaching its line late was handed out as news"
        assert await _scans(graph) == {"a": True, "b": True}
        assert (await _listed(graph), await _pairs(graph)) == ([], [])

    async def test_control_an_entry_edited_after_the_first_pass_is_compared_aloud(self, graph: Neo4jRepository) -> None:
        a, b = await self._written_before_and_landing_after_the_first_pass(graph)
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $e}) SET k.content_hash = 'h2', k.updated_at = datetime()", e=b,
        )

        assert await _listed(graph) == [("b", "main")]
        outcome = await _ask(graph, b, (a, 0.9))

        assert (outcome.raised, await _pairs(graph)) == (1, [("b", "a")])
        assert await _scans(graph) == {"a": True, "b": False}


@pytest.mark.requirement("R-KR-50")
class TestAPairTaskAsksAboutTheNewerOfItsTwoEntries:
    """The reviewer is told which entry of a pair is the newer one — «Newer entry», with both dates
    (`knowledge_review._pair_block`) — and its answer is read from that side. So the side asked about
    is the entry edited later, whichever of the two the sweep happened to list first.

    2026-10-14, the release gate: A and B written 0.75 s apart were compared in one pass, the older
    A was listed first and asked about, the reviewer read A labelled newer beside dates that said
    otherwise and answered «disputes» where B replaced A. On the stand 105 of 947 pair requests had
    been asked about the older entry."""

    async def test_two_new_entries_compared_in_one_pass_ask_about_the_later(self, graph: Neo4jRepository) -> None:
        await _sweep(graph)
        a = await _anchored(graph, "a", "items have no reorder point")
        b = await _anchored(graph, "b", "items restock at their reorder point; this replaces a")
        await _written(graph, a, T0)
        await _written(graph, b, T0 + timedelta(seconds=1))

        outcome = await raise_pair_candidates(graph, project_id=PID, quiet_window=timedelta(0), asks=[
            PairAsk(entry_fqn=a, line_fqn=MAIN, entry_hash=await _hash(graph, a), candidates=((b, 0.9),)),
            PairAsk(entry_fqn=b, line_fqn=MAIN, entry_hash=await _hash(graph, b), candidates=((a, 0.9),)),
        ])

        assert (outcome.raised, await _pairs(graph)) == (1, [("b", "a")]), "the older entry was asked about"
        [request] = await _pair_requests(graph)
        assert request["event_at"] == (T0 + timedelta(seconds=1)).isoformat(), "timed from the older edit"

    async def test_a_pair_is_weighed_by_the_newer_entry_it_asks_about(self, graph: Neo4jRepository) -> None:
        """KR-9: a pair task goes in the queue by what the hook showed of the entry it asks about — the
        newer one, even when the older one is the entry the pass listed and asked with."""
        await _sweep(graph)
        a = await _anchored(graph, "a", "items have no reorder point")
        b = await _anchored(graph, "b", "items restock at their reorder point; this replaces a")
        await _written(graph, a, T0)
        await _written(graph, b, T0 + timedelta(seconds=1))
        reading = Reading({safe_identifier(a): 50, safe_identifier(b): 6}, 14)

        await raise_pair_candidates(graph, project_id=PID, quiet_window=timedelta(0), asks=[
            PairAsk(entry_fqn=a, line_fqn=MAIN, entry_hash=await _hash(graph, a), candidates=((b, 0.9),),
                    reading=reading),
        ])

        [request] = await _pair_requests(graph)
        assert (request["entry_fqn"], request["delivered"]) == (b, 6), "weighed by the entry it does not ask about"

    async def test_a_pair_raised_without_a_reading_carries_no_weight(self, graph: Neo4jRepository) -> None:
        """A sender that could not read the weights raises the task with none — not a zero, which would
        say nobody was shown the entry; the next sweep that reads them weighs it."""
        await _sweep(graph)
        a = await _anchored(graph, "a", "a")
        b = await _anchored(graph, "b", "b")

        await _ask(graph, a, (b, 0.9))

        [request] = await _pair_requests(graph)
        assert "delivered" not in request

    async def test_a_pair_given_the_other_way_round_is_raised_about_the_newer(self, graph: Neo4jRepository) -> None:
        """The one place a pair request is spelled orients it — a caller cannot get it wrong."""
        new, old = await _entry(graph, "new"), await _entry(graph, "old")

        await raise_pair_reviews(graph, project_id=PID, line={"fqn": MAIN, "incarnation": "1"}, now=T0, pairs=[
            PairSpec(entry_fqn=old, entry_hash="h-old", other_entry_fqn=new, other_entry_hash="h-new",
                     written_at=T0.isoformat(), other_written_at=(T0 + timedelta(minutes=5)).isoformat()),
        ])

        [request] = await _pair_requests(graph)
        assert (request["entry_fqn"], request["entry_hash"], request["other_entry_fqn"]) == (new, "h-new", old)
        assert request["not_before"] == (T0 + timedelta(minutes=5) + DEFAULT_QUIET_WINDOW).isoformat()

    async def test_two_entries_edited_at_one_instant_are_one_question_whichever_way_given(
        self, graph: Neo4jRepository,
    ) -> None:
        a, b = await _entry(graph, "a"), await _entry(graph, "b")
        same = T0.isoformat()

        # Two sweeps an hour apart: the raise tells a new request from a known one by when it was raised.
        answers = [
            await raise_pair_reviews(
                graph, project_id=PID, line={"fqn": MAIN, "incarnation": "1"}, now=T0 + timedelta(hours=hour),
                pairs=[PairSpec(entry_fqn=entry, entry_hash="h1", other_entry_fqn=other, other_entry_hash="h1",
                                written_at=same, other_written_at=same)],
            )
            for hour, (entry, other) in enumerate(((a, b), (b, a)))
        ]

        assert answers == [(1, 0, 0), (0, 1, 0)], "the second order asked a second question"
        assert await _pairs(graph) == [("b", "a")], "a tie is broken by the address, the same way every time"
        assert await _pair_requests(graph, "obsolete") == []

    async def test_a_pair_answered_the_older_way_round_is_not_asked_again_at_the_same_texts(
        self, graph: Neo4jRepository,
    ) -> None:
        """Asked before this rule about the older entry and answered, the same two texts are the same
        question the other way round — the comparison of the older entry does not ask it again."""
        await _sweep(graph)
        old = await _anchored(graph, "old", "an old note")
        new = await _anchored(graph, "new", "a new note")
        await _written(graph, old, T0)
        await _written(graph, new, T0 + timedelta(seconds=1))
        await _raise(graph, PID, [RequestSpec(
            entry_fqn=old, line_fqn=MAIN, incarnation="1", entry_hash=await _hash(graph, old), code_signature="",
            reasons=(REASON_SIMILAR_ENTRY,), not_before="", task=KNOWLEDGE_REVIEW_TASK_PAIR,
            other_entry_fqn=new, other_entry_hash=await _hash(graph, new),
        )], T0.isoformat())
        await graph.query("MATCH (r:ClaimReviewRequest {task: 'pair'}) SET r.status = 'answered'")

        outcome = await _ask(graph, old, (new, 0.9))

        assert (outcome.raised, await _pairs(graph)) == (0, [])

    async def test_a_pending_pair_asked_about_the_older_entry_is_asked_again_about_the_newer(
        self, graph: Neo4jRepository,
    ) -> None:
        """A request raised before this rule keeps the person who asked for it, and is said."""
        await _sweep(graph)
        old = await _anchored(graph, "old", "an old note")
        new = await _anchored(graph, "new", "a new note")
        await _written(graph, old, T0)
        await _written(graph, new, T0 + timedelta(seconds=1))
        await _raise(graph, PID, [RequestSpec(
            entry_fqn=old, line_fqn=MAIN, incarnation="1", entry_hash=await _hash(graph, old), code_signature="",
            reasons=(REASON_SIMILAR_ENTRY,), not_before="", task=KNOWLEDGE_REVIEW_TASK_PAIR,
            other_entry_fqn=new, other_entry_hash=await _hash(graph, new),
        )], T0.isoformat())
        await graph.query(
            "MATCH (r:ClaimReviewRequest {task: 'pair'}) SET r.requested_at = $at, r.requested_by = 'a person'",
            at=T0.isoformat(),
        )
        [before] = await _pair_requests(graph)

        report = await _sweep(graph)

        assert (report.pairs_reoriented, await _pairs(graph)) == (1, [("new", "old")])
        [after] = await _pair_requests(graph)
        assert (after["requested_by"], after["requested_at"]) == ("a person", T0.isoformat())
        [obsolete] = await _pair_requests(graph, "obsolete")
        assert (obsolete["fqn"], obsolete["obsoleted_by"]) == (before["fqn"], after["fqn"])
        assert (await _sweep(graph)).pairs_reoriented == 0, "asked once the right way round, it stays"

    async def test_a_pending_pair_asked_about_the_newer_entry_stands(self, graph: Neo4jRepository) -> None:
        """Control: the same pair the right way round is left as it is."""
        await _sweep(graph)
        old = await _anchored(graph, "old", "an old note")
        new = await _anchored(graph, "new", "a new note")
        await _written(graph, old, T0)
        await _written(graph, new, T0 + timedelta(seconds=1))
        await _raise(graph, PID, [RequestSpec(
            entry_fqn=new, line_fqn=MAIN, incarnation="1", entry_hash=await _hash(graph, new), code_signature="",
            reasons=(REASON_SIMILAR_ENTRY,), not_before="", task=KNOWLEDGE_REVIEW_TASK_PAIR,
            other_entry_fqn=old, other_entry_hash=await _hash(graph, old),
        )], T0.isoformat())
        [before] = await _pair_requests(graph)

        report = await _sweep(graph)

        assert (report.pairs_reoriented, [r["fqn"] for r in await _pair_requests(graph)]) == (0, [before["fqn"]])

    async def test_a_pending_pair_about_an_older_text_of_its_entry_is_left_to_the_pass_that_lists_it(
        self, graph: Neo4jRepository,
    ) -> None:
        """The request is about a text the entry no longer has; the edit lists the entry again, and that
        comparison — not this request — asks about the pair now."""
        await _sweep(graph)
        old = await _anchored(graph, "old", "an old note")
        new = await _anchored(graph, "new", "a new note")
        await _written(graph, old, T0)
        await _written(graph, new, T0 + timedelta(seconds=1))
        await _raise(graph, PID, [RequestSpec(
            entry_fqn=old, line_fqn=MAIN, incarnation="1", entry_hash="h-a-text-it-no-longer-has",
            code_signature="", reasons=(REASON_SIMILAR_ENTRY,), not_before="", task=KNOWLEDGE_REVIEW_TASK_PAIR,
            other_entry_fqn=new, other_entry_hash=await _hash(graph, new),
        )], T0.isoformat())

        assert (await _sweep(graph)).pairs_reoriented == 0


@pytest.mark.requirement("R-KR-36")
async def test_the_panel_counts_what_was_raised_per_reason(graph: Neo4jRepository) -> None:
    """KC-2.20: what the mechanics found to ask about is visible before anyone answers — every
    request raised inside the window, a set-aside one too, per reason; one closed without review as
    out of scope is not a reason found (2026-10-07: 10 710 such, nearly all closed, read as work)."""
    new, a = await _entry(graph, "new"), await _entry(graph, "a")
    await _pair(graph, new, a)
    await _pair(graph, new, a, other_hash="h2")  # sets the first aside: still a reason found
    await _raise(graph, PID, [RequestSpec(
        entry_fqn=new, line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature="sig-1",
        reasons=(REASON_CODE_CHANGED,), not_before="",
    )], datetime.now(UTC).isoformat())
    await _raise(graph, PID, [RequestSpec(
        entry_fqn=a, line_fqn=FEAT, incarnation="1", entry_hash="h1", code_signature="sig-2",
        reasons=(REASON_BORROWED,), not_before="",
    )], datetime.now(UTC).isoformat())
    await graph.query(
        "MATCH (r:ClaimReviewRequest {entry_fqn: $a, line_fqn: $feat}) SET r.status = 'obsolete', r.cause = $cause",
        a=a, feat=FEAT, cause=CAUSE_BORROWED_NOT_A_CHANGE,
    )
    await graph.query("MATCH (r:ClaimReviewRequest) SET r.raised_at = $now", now=datetime.now(UTC).isoformat())

    [health] = [h for h in await knowledge_review_health(graph) if h.project_id == PID]

    assert dict(health.raised_by_reason) == {"code_changed": 1, "similar_entry": 2}
