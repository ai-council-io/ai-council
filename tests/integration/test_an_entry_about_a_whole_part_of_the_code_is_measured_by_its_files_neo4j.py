"""An entry bound to a whole part of the code — a source file, a module, a directory, a package — and
naming none of its code is measured by the files under that binding (R-KR-57, KC-2.28), against a real
Neo4j.

An entry is measured by the finest code it names: functions and classes, files no parser reads
(R-KR-56). An entry that names none of it but is bound to `services/mcp-server/.../tools` had a
position with no code, and a position with no code is never asked about — whatever happened under
the directory. Its stand-in now is the files under the binding, each by its `file_fingerprint`, so a
change of one of them is a code task with that file's diff, like a function's.

WHAT TURNS THESE RED: the stand-in not taken (the position stays empty); taken for an entry that
names a function (every edit of a neighbour asks about it — the noise the rule is measured against);
a module, a package or a directory not walked to its files; a position written before the rule
never given its files, or given them again every pass; a verdict that named no code leaving its
position empty; a branch changing a file under the directory not asking.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import set_branch_parent, set_overlay_watermark, upsert_branch
from graph_service.domain.claim_application import apply_answered_reviews, capture_code_checks
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_review_queue import (
    OUTCOME_ANSWERED,
    ReviewOutcome,
    lease_claim_reviews,
    record_claim_review_outcomes,
)
from graph_service.domain.claim_reviews import (
    REASON_BORROWED,
    REASON_CODE_CHANGED,
    RequestSpec,
    SweepReport,
    _raise,
    request_fqn,
    sweep_claim_reviews,
)
from graph_service.domain.claims import (
    BaselineRow,
    ClaimContent,
    ClaimOp,
    CodeCheck,
    apply_claim_delta,
    write_baseline_positions,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "57575757-5757-5757-5757-575757575757"
REPO = "58585858-5858-5858-5858-585858585858"
MAIN = f"{PID}::branch/{REPO}/main"
FEAT_OVERLAY = overlay_project_id(PID, branch_overlay_key(REPO, "feat"))
T0 = datetime(2026, 10, 9, 6, 0, tzinfo=UTC)

TOOLS = "directory/ai-council/svc/tools"
SVC = "directory/ai-council/svc"
A, B, OTHER = "file/ai-council/svc/tools/a.py", "file/ai-council/svc/tools/b.py", "file/ai-council/svc/other.py"
ICON = "file/ai-council/svc/tools/icon.png"
MODULE_A = "python_module/ai-council.svc.tools.a"
PACKAGE = "python_package/ai-council.svc.tools"
RUN = "python_function/ai-council.svc.tools.a.run"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-57")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """Line ``main`` at ``c1``: ``svc/tools`` holds ``a.py`` (defining ``run``), ``b.py`` and an image;
    ``svc`` holds ``tools`` and ``other.py``; module ``a`` is mapped to ``a.py``, package ``tools`` to
    its directory — the shapes the analysis writes."""
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
                tip_sha="c1",
            )
            for directory in (SVC, TOOLS):
                path = directory.removeprefix("directory/")
                await repo.upsert_node("Directory", f"{PID}::{directory}", {
                    "project_id": PID, "path": path, "name": path.rsplit("/", 1)[-1],
                })
            await _contains(repo, SVC, TOOLS)
            for file, parent in ((A, TOOLS), (B, TOOLS), (OTHER, SVC), (ICON, TOOLS)):
                await _file(repo, file, None if file == ICON else f"fp-{_name(file)}-1")
                await _contains(repo, parent, file)
            await repo.upsert_node("Function", f"{PID}::{RUN}", {
                "project_id": PID, "name": "run", "file_path": "ai-council/svc/tools/a.py",
                "ast_fingerprint": "fp-run-1", "start_line": 3, "end_line": 9,
            })
            await repo.upsert_node("PythonModule", f"{PID}::{MODULE_A}", {"project_id": PID, "name": "a"})
            await repo.upsert_node("PythonPackage", f"{PID}::{PACKAGE}", {"project_id": PID, "name": "tools"})
            await repo.query(
                "MATCH (m:PythonModule {fqn: $m}), (p:PythonPackage {fqn: $p}), (f:File {fqn: $f}), "
                "(d:Directory {fqn: $d}) SET m:CodeModule, p:CodePackage "
                "MERGE (m)-[:MAPPED_TO]->(f) MERGE (p)-[:MAPPED_TO]->(d) MERGE (p)-[:CONTAINS]->(m)",
                m=f"{PID}::{MODULE_A}", p=f"{PID}::{PACKAGE}", f=f"{PID}::{A}", d=f"{PID}::{TOOLS}",
            )
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _name(identity: str) -> str:
    return identity.rsplit("/", 1)[-1].split(".", 1)[0]


async def _contains(repo: Neo4jRepository, parent: str, child: str, *, layer: str = PID) -> None:
    await repo.query(
        "MATCH (p:Entity {fqn: $p}), (c:Entity {fqn: $c}) MERGE (p)-[:CONTAINS]->(c)",
        p=f"{layer}::{parent}", c=f"{layer}::{child}",
    )


async def _file(repo: Neo4jRepository, identity: str, fingerprint: str | None, *, layer: str = PID) -> None:
    """A source file as the inventory writes it: parsed into symbols, so no `content_fingerprint`, and
    the fingerprint of its whole text as `file_fingerprint` (KC-2.22) — None for a binary file."""
    path = identity.removeprefix("file/")
    await repo.upsert_node("File", f"{layer}::{identity}", {
        "project_id": layer, "path": path, "name": path.rsplit("/", 1)[-1],
        "extension": "." + path.rsplit(".", 1)[-1],
        **({"file_fingerprint": fingerprint} if fingerprint else {}),
    })


async def _entry(
    repo: Neo4jRepository, name: str, *documents: str, text: str = "The tools answer agents' questions.",
    branch: str = "main",
) -> str:
    """An entry written on ``branch`` bound to ``documents`` — its text names no code by default."""
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": PID, "title": name, "type": "note", "content_hash": "h1", "content": text,
    })
    await anchor_entry(repo, project_id=PID, entry_fqn=fqn,
                       anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="c1")])
    for target in documents:
        await repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}), (d:Entity {fqn: $d}) MERGE (k)-[:DOCUMENTS]->(d)",
            k=fqn, d=f"{PID}::{target}",
        )
    return fqn


async def _sweep(repo: Neo4jRepository) -> SweepReport:
    return await sweep_claim_reviews(repo, project_id=PID, quiet_window=timedelta(0))


async def _code(repo: Neo4jRepository, entry: str, line: str = MAIN) -> dict[str, str] | None:
    rows = await repo.query(
        "MATCH (:KnowledgeEntry {fqn: $e})-[:HAS_CLAIM]->(c:KnowledgeClaim)-[:CLAIMED_ON]->(:Branch {fqn: $b}) "
        "RETURN c.verified_fingerprints AS code", e=entry, b=line,
    )
    return json.loads(str(rows[0]["code"])) if rows else None


async def _pending(repo: Neo4jRepository) -> list[tuple[str, str, tuple[str, ...]]]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid, status: 'pending'}) "
        "RETURN r.entry_fqn AS entry, r.line_fqn AS line, r.reasons AS reasons ORDER BY entry", pid=PID,
    )
    return [
        (str(r["entry"]).rsplit("/", 1)[-1], str(r["line"]).rsplit("/", 1)[-1], tuple(r["reasons"]))
        for r in rows
    ]


async def _feat_worked_on(repo: Neo4jRepository) -> None:
    """``feat`` as a line somebody works on: a commit on record (KR-16), and moved off the tip it was born
    at — cut at ``cut`` and committed to since, now at ``s1``. A line still at its first recorded tip is a
    snapshot nobody works on (KR-19)."""
    for tip in ("cut", "s1"):
        await upsert_branch(repo, project_id=PID, repo_id=REPO, name="feat", tip_sha=tip)


class TestAnEntryAboutASourceFile:
    async def test_its_position_holds_the_whole_file_and_raises_nothing(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "about-a", A)

        report = await _sweep(graph)

        assert await _code(graph, entry) == {A: "fp-a-1"}
        assert (report.baselined, report.raised) == (1, 0), "a save is no reason (R-KR-01)"

    async def test_the_file_changing_raises_one_code_task(self, graph: Neo4jRepository) -> None:
        await _entry(graph, "about-a", A)
        await _sweep(graph)
        await _file(graph, A, "fp-a-2")

        report = await _sweep(graph)

        assert report.found == {REASON_CODE_CHANGED: 1}
        assert await _pending(graph) == [("about-a", "main", (REASON_CODE_CHANGED,))]

    async def test_another_file_changing_raises_nothing(self, graph: Neo4jRepository) -> None:
        """Control: the change has to be under the binding."""
        await _entry(graph, "about-a", A)
        await _sweep(graph)
        await _file(graph, B, "fp-b-2")

        assert ((await _sweep(graph)).found, await _pending(graph)) == ({}, [])


class TestAnEntryAboutAModuleADirectoryOrAPackage:
    async def test_a_module_is_measured_by_its_file(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "about-module", MODULE_A)

        await _sweep(graph)

        assert await _code(graph, entry) == {A: "fp-a-1"}

    async def test_a_directory_is_measured_by_every_file_under_it_that_has_text(
        self, graph: Neo4jRepository,
    ) -> None:
        """Nested directories included; an image has no text to measure and is left out."""
        entry = await _entry(graph, "about-svc", SVC)

        await _sweep(graph)

        assert await _code(graph, entry) == {A: "fp-a-1", B: "fp-b-1", OTHER: "fp-other-1"}

    async def test_a_package_is_measured_by_the_files_of_its_directory(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "about-package", PACKAGE)

        await _sweep(graph)

        assert await _code(graph, entry) == {A: "fp-a-1", B: "fp-b-1"}

    async def test_a_file_under_the_directory_changing_raises_one_task_and_one_outside_none(
        self, graph: Neo4jRepository,
    ) -> None:
        await _entry(graph, "about-tools", TOOLS)
        await _sweep(graph)
        await _file(graph, OTHER, "fp-other-2")
        assert (await _sweep(graph)).found == {}, "other.py is not under svc/tools"

        await _file(graph, B, "fp-b-2")

        assert (await _sweep(graph)).found == {REASON_CODE_CHANGED: 1}


class TestAnEntryThatNamesCode:
    async def test_is_measured_by_what_it_names_and_not_by_the_file_around_it(
        self, graph: Neo4jRepository,
    ) -> None:
        """The noise the rule is measured against: an entry about ``run`` bound to its whole file too
        would be asked about on every edit of the file's other code. 1 079 entries in 14 days on the
        largest base, against 65 when only entries naming no code take their files (R-KR-57)."""
        entry = await _entry(graph, "about-run", A, text="`run` answers every tool call.")
        await _sweep(graph)
        assert await _code(graph, entry) == {RUN: "fp-run-1"}

        await _file(graph, A, "fp-a-2")

        assert (await _sweep(graph)).found == {}, "run is unchanged; the rest of a.py is not its code"

    async def test_a_documented_function_wins_over_a_documented_directory(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "about-run-in-tools", TOOLS, RUN)

        await _sweep(graph)

        assert await _code(graph, entry) == {RUN: "fp-run-1"}

    async def test_the_files_leave_the_position_once_its_text_names_code(self, graph: Neo4jRepository) -> None:
        """A stand-in is for no code: an edit that names ``run`` measures the entry by ``run`` alone."""
        entry = await _entry(graph, "about-tools", TOOLS)
        await _sweep(graph)
        assert await _code(graph, entry) == {A: "fp-a-1", B: "fp-b-1"}

        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}) SET k.content = '`run` answers every call.', "
            "k.content_hash = 'h2'", k=entry,
        )
        await _sweep(graph)

        assert await _code(graph, entry) == {RUN: "fp-run-1"}


class TestAPositionWrittenBeforeTheRule:
    async def _position_with_no_code(self, graph: Neo4jRepository, entry: str) -> None:
        """What detection 0 wrote for such an entry before R-KR-57: a position holding no code."""
        await write_baseline_positions(graph, project_id=PID, line_fqn=MAIN, incarnation="1", rows=[
            BaselineRow(entry_fqn=entry, entry_hash="h1", check=CodeCheck(commit="c1", fingerprints={})),
        ])
        assert await _code(graph, entry) == {}

    async def test_is_given_its_files_once_and_raises_nothing_for_them(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "about-tools", TOOLS)
        await self._position_with_no_code(graph, entry)

        report = await _sweep(graph)

        assert await _code(graph, entry) == {A: "fp-a-1", B: "fp-b-1"}
        assert (report.baselines_retaken, report.raised) == (1, 0), "measured from here: nothing moved"
        assert (await _sweep(graph)).baselines_retaken == 0, "taken once, not every pass"

        await _file(graph, A, "fp-a-2")
        assert (await _sweep(graph)).found == {REASON_CODE_CHANGED: 1}

    async def test_a_binding_with_nothing_to_measure_is_not_asked_every_pass(
        self, graph: Neo4jRepository,
    ) -> None:
        """Control for the retake: an image has no text — taken once, found nothing, left."""
        entry = await _entry(graph, "about-icon", ICON)
        await self._position_with_no_code(graph, entry)

        first = await _sweep(graph)
        second = await _sweep(graph)

        assert (first.baselines_retaken, second.baselines_retaken) == (1, 0)
        assert await _code(graph, entry) == {}


def _answer(checked: list[str]) -> str:
    """A code task's verdict as the run stores it (`knowledge_review.verdict_json`'s shape)."""
    return json.dumps({
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "code_description",
        "still_holds": "yes", "divergence": "", "relation": "", "what": "",
        "grounds": [{"source": "code", "ref": "", "quote": "answers"}], "checked_symbols": checked,
        "form": KNOWLEDGE_REVIEW_TASK_CODE, "entry_fqn": "", "other_entry_fqn": "",
    }, sort_keys=True)


async def _verdict(graph: Neo4jRepository, entry: str, checked: list[str]) -> None:
    """A code verdict down the producer's road: raised, leased, answered, its code captured, applied."""
    spec = RequestSpec(
        entry_fqn=entry, line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature="sig",
        reasons=(REASON_CODE_CHANGED,), not_before=T0.isoformat(),
    )
    await _raise(graph, PID, [spec], T0.isoformat())
    fqn = request_fqn(PID, spec)
    lease = await lease_claim_reviews(
        graph, project_id=PID, run_id="run-1", limit=5, lease_for=timedelta(minutes=30),
        now=T0 + timedelta(minutes=1),
    )
    assert fqn in {item.request_fqn for item in lease.items}
    await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", now=T0 + timedelta(minutes=2), outcomes=[
        ReviewOutcome(
            request_fqn=fqn, kind=OUTCOME_ANSWERED, answer_json=_answer(checked), model="sonnet",
            answered_by=("claude-sonnet-5",), reviewed_hash="h1", checked_sha=lease.checkout_sha,
            checked_committed_at=T0.isoformat(), passes=1, first_answered_by=("claude-sonnet-5",),
            prompt_identity="kr-1",
        ),
    ])
    await capture_code_checks(graph, project_id=PID, request_fqns=[fqn])
    report = await apply_answered_reviews(graph, project_id=PID)
    assert report.states[fqn][0] == "applied", report.states[fqn]


class TestAVerdict:
    async def test_that_named_no_code_takes_the_files_under_the_binding(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "about-tools", TOOLS)

        await _verdict(graph, entry, checked=[])

        assert await _code(graph, entry) == {A: "fp-a-1", B: "fp-b-1"}

    async def test_that_named_a_function_takes_only_the_function(self, graph: Neo4jRepository) -> None:
        """Control: the stand-in is for no code, not beside it."""
        entry = await _entry(graph, "about-tools", TOOLS)

        await _verdict(graph, entry, checked=["run"])

        assert await _code(graph, entry) == {RUN: "fp-run-1"}

    async def test_that_named_a_function_does_not_take_the_source_file_the_entry_is_bound_to(
        self, graph: Neo4jRepository,
    ) -> None:
        """A source file carries a fingerprint of its whole text now; a verdict taking every binding
        would measure the entry about ``run`` by every edit of ``a.py``."""
        entry = await _entry(graph, "about-a", A)

        await _verdict(graph, entry, checked=["run"])

        assert await _code(graph, entry) == {RUN: "fp-run-1"}


class TestABranchChangingAFileUnderTheBinding:
    @pytest.mark.parametrize("binding", [TOOLS, PACKAGE, MODULE_A, A], ids=["directory", "package", "module", "file"])
    async def test_asks_on_the_branch_about_a_reviewed_entry_bound_to_the_part_holding_it(
        self, graph: Neo4jRepository, binding: str,
    ) -> None:
        """A position review checked on ``main`` is read by ``feat``; ``feat`` changed ``b.py`` — or
        ``a.py`` for an entry bound to ``a`` alone — under the part of the code the entry is bound to:
        the branch asks (detection 2)."""
        await _feat_worked_on(graph)
        await set_branch_parent(graph, project_id=PID, repo_id=REPO, child="feat", parent="main")
        entry = await _entry(graph, "about-tools", binding)
        outcome = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1",
            content=ClaimContent(
                kind="code_description",
                check=CodeCheck(commit="c1", fingerprints={A: "fp-a-1", B: "fp-b-1"}),
            ),
        )])
        assert not outcome.refused, outcome.refused
        await _file(graph, A if binding in (MODULE_A, A) else B, "fp-feat", layer=FEAT_OVERLAY)
        await set_overlay_watermark(graph, project_id=PID, repo_id=REPO, name="feat", sha="s1")

        report = await _sweep(graph)

        assert report.found == {REASON_BORROWED: 1}
        assert await _pending(graph) == [("about-tools", "feat", (REASON_BORROWED,))]

