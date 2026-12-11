"""Property 1 of the plan, moved off paper: the result outlives the run that made it.

    "A run does not have to finish. It is resumable and monotonic: a checked unit is
     a stored result, not a line in the process's log."

The tracker held this open with an exact reason: `compose_run` built the nodes and
**nobody wrote them to a graph**, so the property was true on paper and untested
in fact. Two things were missing, and only one of them was the write.

The other was the READ. `READ_REVIEW_STATE` answers "was this line reviewed";
`READ_REVIEW_FINDINGS` answers "what was raised". Neither reads
`:ReviewUnitResult`, so nothing could give `restore_results` its rows — the
reconciliation had a writer and no way back.

**Why this is an integration test.** A fake graph is written by the author who
holds the belief about what gets stored, so a round trip through one proves the
author consistent with themselves. The claim here is that a real database keeps
the nodes and a real query finds them again, and only a real database can refuse.

**The second half runs on objects the first half never touched** — a new stub, a
new reader, a new `plan_run`. Reusing the first run's map in memory would be the
"line in the log of a process" the property exists to rule out.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TypedDict
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    BatchUpsertRequest,
    BatchUpsertResponse,
    QueryRequest,
    QueryResponse,
)
from ai_council_shared.overlays import branch_overlay_id
from graph_service.domain.overlay_prune import prune_overlay
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from review_service.dismissals import GraphReviewDismissals
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.persist import FINDING_LABEL, compose_run
from review_service.domain.plan import plan_run
from review_service.domain.reconcile import UNCONFIRMED_BY_SECOND_PASS, Ledger, Outcome
from review_service.domain.run import FindingRetirement, RunReport, SecondPassJudge, run_review
from review_service.domain.second_pass import SecondPassVerdict
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    ReviewerIdentity,
    RuleIdentity,
    fingerprint,
    select_units,
    supplied_files,
)
from review_service.graph_reader import GraphReviewStateReader
from review_service.graph_writer import GraphReviewStateWriter
from testcontainers.community.neo4j import Neo4jContainer

from tests.scale_profile import BIG_CRM, HEADROOM
from tests.unit.test_review_service.test_a_new_verdict_retires_the_findings_of_the_old_one import (
    _A,
    _B,
    _PLACED,
    _UNPLACED,
    _judging,
    _Pass,
)
from tests.unit.test_review_service.test_a_new_verdict_retires_the_findings_of_the_old_one import (
    _hunks as _two_file_hunks,
)
from tests.unit.test_review_service.test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _LINE as _RUN_LINE,
)
from tests.unit.test_review_service.test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _OVERLAY as _RUN_OVERLAY,
)
from tests.unit.test_review_service.test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _REVIEWER as _RUN_REVIEWER,
)
from tests.unit.test_review_service.test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _Judge,
    _rules,
)

PID = "11111111-1111-1111-1111-111111111111"


class _Line(TypedDict):
    """The line's address, TYPED: a `dict[str, str]` unpacked with `**` type-checks
    against EVERY keyword parameter of the callee, so the day `store` grew `retire`
    this dict claimed a string could land there."""

    project_id: str
    repo_id: str
    branch: str


_LINE: _Line = {"project_id": PID, "repo_id": "repo-1", "branch": "feat/x"}
_FILES = ("api/gateway.py", "api/routes.py", "svc/worker.py")
_REVIEWER = ReviewerIdentity(reviewer_class="claude", prompt_text="review this")
_OVERLAY = OverlayWatermark(tip_sha="tip1", base_sha="base1")
_RULE = RuleIdentity(fqn=f"{PID}::convention/thin-gateway", content_hash="h1")


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        # The line has to exist: both reads join the branch for its incarnation,
        # and a line the graph never heard of is a different answer from a line
        # nobody reviewed.
        await repo.query(
            "MERGE (b:Branch {project_id: $pid, repo_id: $repo, name: $branch}) "
            "SET b.incarnation = '1'",
            pid=PID, repo=_LINE["repo_id"], branch=_LINE["branch"],
        )
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


class _Stub:
    """A graph-service stub over a REAL repository.

    Only the two RPCs this round trip uses. It exists because the reader and the
    writer take a `GraphServiceStub` — the same seam production uses — and the
    point of this test is that everything between them is real.
    """

    def __init__(self, repo: Neo4jRepository) -> None:
        self._repo = repo

    async def batch_upsert(self, request: BatchUpsertRequest) -> BatchUpsertResponse:
        # graph-service's OWN handler, not a MERGE written here. The hand-written one left out
        # the `:Entity` label every production write adds — and `:Entity` is what the overlay
        # prune matches on, so a review stored by that MERGE was invisible to the prune that
        # deleted production's (ADR-171). It also ignored `absent_properties`.
        return await GraphServiceImpl(repository=self._repo).batch_upsert(request)

    async def query(self, request: QueryRequest) -> QueryResponse:
        # graph-service's OWN handler, as for the write: it decodes the parameters (a JSON list,
        # `$stamps` of the finality read, ADR-170, becomes a list again), enforces the declared
        # access mode, and writes the reply with the codec every reader reads (ADR-218).
        return await GraphServiceImpl(repository=self._repo).query(request)


def _prints(units: tuple, *, material: dict[str, str] | None = None) -> dict:
    # `material`, not diff text: the producer decides what identifies what a unit
    # is judged on — hunk bodies on the supplied road, a blob sha on the branch
    # road — and `fingerprint` only hashes whatever it is handed. A per-path
    # default keeps the units distinguishable, which is all this file needs.
    material = material or {}
    return {
        u.key: fingerprint(
            key=u.key,
            material=material.get(u.key.path, f"@@ {u.key.path} @@"),
            rules=(_RULE,) if u.key.path.startswith("api/") else (),
            reviewer=_REVIEWER,
            group_anchor=u.key.path.rsplit("/", 1)[0],
            overlay=_OVERLAY,
        )
        for u in units
    }


async def _a_completed_run(repo: Neo4jRepository, prints: dict, units: tuple) -> None:
    """Run one, ending in a graph write through the real writer."""
    ledger = Ledger(units)
    for unit in units:
        ledger.record(unit.key, Outcome.CHECKED)
    nodes = compose_run(**_LINE, incarnation="1", ledger=ledger, fingerprints=prints, reach=None)

    outcome = await GraphReviewStateWriter(_Stub(repo)).store(  # type: ignore[arg-type]
        **_LINE, nodes=nodes)
    assert outcome.stored, outcome.reason


@pytest.mark.integration
@pytest.mark.asyncio
class TestAStoredRunOutlivesItsProcess:
    async def test_a_second_run_reuses_what_the_first_one_wrote(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The property, end to end and across object graphs.

        The first run's `Ledger`, its node objects and its writer are all gone by
        the time the second run plans. The only thing connecting them is the
        database.
        """
        units = select_units([
            DiffFile(operation="modified", path=p) for p in _FILES
        ])
        await _a_completed_run(graph_repo, _prints(units), units)

        # --- nothing below shares an object with the run above ---
        reader = GraphReviewStateReader(_Stub(graph_repo))  # type: ignore[arg-type]
        stored = await reader.read_unit_results(**_LINE)
        plan = plan_run(units, fingerprints=_prints(units),
                        stored=stored, allow_reuse=True)

        assert set(stored) == set(_FILES), (
            f"the graph gave back {sorted(stored)}; the reconciliation can only "
            f"reuse what it can read"
        )
        assert plan.nothing_to_do
        assert plan.reused == len(_FILES)

    async def test_one_moved_input_survives_the_round_trip(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The control, and it is what makes the test above mean anything.

        A reader that returned the same rows for everything — or a writer that
        stored one fingerprint for every unit — would satisfy "all reused"
        perfectly. Only an input that must NOT be reused separates them.
        """
        units = select_units([
            DiffFile(operation="modified", path=p) for p in _FILES
        ])
        await _a_completed_run(graph_repo, _prints(units), units)

        reader = GraphReviewStateReader(_Stub(graph_repo))  # type: ignore[arg-type]
        stored = await reader.read_unit_results(**_LINE)
        plan = plan_run(
            units,
            fingerprints=_prints(units, material={"svc/worker.py": "@@ moved @@"}),
            stored=stored, allow_reuse=True,
        )

        assert {p.unit.key.path for p in plan.pending} == {"svc/worker.py"}
        assert plan.reused == 2

    async def test_a_line_nobody_reviewed_reads_empty_rather_than_failing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """An empty map is a FACT — `decide_reuse` reads it as "check it".

        Asserted because the failure this guards is the opposite: a read that
        errored and returned empty would re-review a whole line and report it as
        first-time work, with nothing anywhere saying so.
        """
        reader = GraphReviewStateReader(_Stub(graph_repo))  # type: ignore[arg-type]

        assert await reader.read_unit_results(**_LINE) == {}

    async def test_another_line_cannot_read_this_one_s_results(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The overlay boundary, on the read this test just added.

        A stored result found across lines would let one branch reuse a verdict
        computed against another branch's code — the failure the whole overlay
        address exists to prevent, arriving through a query instead of through a
        scope.
        """
        units = select_units([
            DiffFile(operation="modified", path=p) for p in _FILES
        ])
        await _a_completed_run(graph_repo, _prints(units), units)
        await graph_repo.query(
            "MERGE (b:Branch {project_id: $pid, repo_id: $repo, name: 'feat/other'}) "
            "SET b.incarnation = '1'",
            pid=PID, repo=_LINE["repo_id"],
        )

        reader = GraphReviewStateReader(_Stub(graph_repo))  # type: ignore[arg-type]
        other = await reader.read_unit_results(
            project_id=PID, repo_id=_LINE["repo_id"], branch="feat/other")

        assert other == {}

    async def test_another_project_cannot_answer_for_this_line(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The overlay-prefix guard, on the one input that shows it working.

        Found by mutation: replacing `WHERE u.project_id STARTS WITH
        $overlay_prefix` with `WHERE true` left every other test in this file
        GREEN. The join is on `repo_id` / `branch` / `incarnation`, and none of
        those is namespaced — matching on them alone leans on `repo_id` being
        globally unique, which is a property of the DATA and not of the schema.

        So the discriminating input is a foreign project's node wearing the same
        three join keys. Without the guard it is indistinguishable from ours, and
        this line would reuse a verdict computed against somebody else's code.
        """
        units = select_units([
            DiffFile(operation="modified", path=p) for p in _FILES
        ])
        await _a_completed_run(graph_repo, _prints(units), units)

        foreign = "99999999-9999-9999-9999-999999999999"
        await graph_repo.query(
            "MERGE (u:ReviewUnitResult {fqn: $fqn}) SET u.project_id = $scope, "
            "u.repo_id = $repo, u.branch = $branch, u.incarnation = '1', "
            "u.path = $path, u.fingerprint = 'foreign-verdict', "
            "u.operation = 'modified', u.outcome = 'checked'",
            fqn=f"{foreign}::overlay/branch/{_LINE['repo_id']}/feat-x::review/unit/1-x",
            scope=f"{foreign}::overlay/branch/{_LINE['repo_id']}/feat-x",
            repo=_LINE["repo_id"], branch=_LINE["branch"], path="api/gateway.py",
        )

        reader = GraphReviewStateReader(_Stub(graph_repo))  # type: ignore[arg-type]
        stored = await reader.read_unit_results(**_LINE)

        assert set(stored) == set(_FILES), "the read picked up a foreign row"
        assert stored["api/gateway.py"].fingerprint != "foreign-verdict", (
            "another project's verdict answered for this line — the join keys "
            "are not namespaced, so only the overlay prefix separates them"
        )

    async def test_an_interrupted_run_reports_what_it_covered_and_what_it_did_not(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Property 4, across a real store: the report is complete at any moment.

        A run checks two of four units and stops — a time budget, an operator, a
        crash. Everything it did survives; everything it did not is NAMED as
        unfinished rather than absent. The second run then costs exactly the two
        it never reached.

        **`finalise()` is deliberately not called mid-flight.** It sweeps
        unreached units into `failed`, which is right at the end of a run and a
        lie in the middle of one — it would report units still owed an outcome as
        having failed. Progress is `outstanding()`, and this test asserts the
        difference rather than trusting the docstring.
        """
        files = ("api/gateway.py", "api/routes.py", "svc/worker.py", "docs/n.md")
        units = select_units([
            DiffFile(operation="modified", path=p) for p in files
        ])
        prints = _prints(units)

        # --- run one, interrupted after two units ---
        ledger = Ledger(units)
        for unit in units[:2]:
            ledger.record(unit.key, Outcome.CHECKED)

        assert len(ledger.outstanding()) == 2, "the interruption is the input here"
        nodes = compose_run(
        reach=None,
            **_LINE, incarnation="1", ledger=ledger, fingerprints=prints,
            truncated="the run was stopped",
        )
        outcome = await GraphReviewStateWriter(_Stub(graph_repo)).store(  # type: ignore[arg-type]
            **_LINE, nodes=nodes)
        assert outcome.stored, outcome.reason

        # --- run two, on a fresh reader, plans only what run one never reached ---
        reader = GraphReviewStateReader(_Stub(graph_repo))  # type: ignore[arg-type]
        stored = await reader.read_unit_results(**_LINE)
        plan = plan_run(units, fingerprints=prints, stored=stored, allow_reuse=True)

        assert plan.reused == 2, (
            "the interrupted run's work did not survive; a resumed run that "
            "redoes everything is not resumable, it is just a second run"
        )
        assert {p.unit.key.path for p in plan.pending} == set(files[2:])
        assert all("no stored result" in p.reason for p in plan.pending), (
            "the units run one never reached must read as UNDONE, not as failed "
            "and not as absent"
        )

        # Only a run with nothing pending may finalise: there the sweep reaches
        # nothing. Here it would call two units in flight `failed`.
        assert not plan.nothing_to_do

    async def test_a_failed_unit_is_re_checked_rather_than_healed_by_the_store(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The sharpest "not covered": a unit with an outcome that is not a verdict.

        A unit the run never reached is obviously undone. A unit that FAILED is
        the harder case — it HAS an outcome, so a store that filed it would hand
        the next run a fingerprint, `decide_reuse` would match it, and the unit
        would come back REUSED. Truncation would heal itself into completeness in
        one pass, and no surface would ever show the difference.

        The rule lives in `_is_storable` and is guarded on the domain. It is
        asserted again HERE because this file's subject is the report — and a
        failure is what "not covered" looks like when it is not simply absent.

        Found by mutation: relaxing `_is_storable` to store any outcome left
        every other test in this file green, because unreached units never enter
        `Ledger.results()` at all and so never reach the rule.
        """
        files = ("api/gateway.py", "api/routes.py", "svc/worker.py", "docs/n.md")
        units = select_units([
            DiffFile(operation="modified", path=p) for p in files
        ])
        prints = _prints(units)

        ledger = Ledger(units)
        ledger.record(units[0].key, Outcome.CHECKED)
        ledger.record(units[1].key, Outcome.CHECKED)
        ledger.record(units[2].key, Outcome.FAILED, reason="the model refused")
        # units[3] is never reached at all — the other shape of "not covered".

        nodes = compose_run(
        reach=None,
            **_LINE, incarnation="1", ledger=ledger, fingerprints=prints,
            truncated="the run was stopped",
        )
        outcome = await GraphReviewStateWriter(_Stub(graph_repo)).store(  # type: ignore[arg-type]
            **_LINE, nodes=nodes)
        assert outcome.stored, outcome.reason

        reader = GraphReviewStateReader(_Stub(graph_repo))  # type: ignore[arg-type]
        stored = await reader.read_unit_results(**_LINE)
        plan = plan_run(units, fingerprints=prints, stored=stored, allow_reuse=True)

        assert set(stored) == set(files[:2]), (
            f"the graph is offering {sorted(set(stored) - set(files[:2]))} to the "
            f"next run; a unit that failed was never reviewed, so reusing it "
            f"would report coverage nobody produced"
        )
        assert {p.unit.key.path for p in plan.pending} == set(files[2:])
        assert plan.reused == 2


# --- a verdict is reused only when it is final (ADR-170) ------------------------------
#
# The run, the writer, the reader and the mark are the production ones; only the model is a
# double. The unit-test side of the same property —
# `tests/unit/test_review_service/test_a_finding_the_second_pass_did_not_confirm_is_judged_again.py`
# — answers the reads with a fake, so what the Cypher DOES is asserted here, on a real database.


class _Refusing:
    """The second pass the stand met on 2026-09-27: asked, and the answer was not an answer."""

    async def __call__(self, findings: object, hunks: object) -> SecondPassVerdict:
        return SecondPassVerdict(unreadable_reason="You've hit your weekly limit")


async def _line(repo: Neo4jRepository, branch: str) -> None:
    await repo.query(
        "MERGE (b:Branch {project_id: $pid, repo_id: $repo, name: $branch}) "
        "SET b.incarnation = '1'",
        pid=_RUN_LINE["project_id"], repo=_RUN_LINE["repo_id"], branch=branch,
    )


async def _run_on(
    branch: str, *, judge: _Judge, stored: dict | None = None,
    second_pass: SecondPassJudge | None = None, whole_change: bool = False,
    only: frozenset[str] | None = None,
) -> RunReport:
    """`run_review` over the retirement test's two files — or ``only`` those of them — on any
    branch of its line. ``whole_change`` as the road would say it: the branch road's material
    is the line's whole change, a caller's diff is a slice."""
    hunks = [h for h in _two_file_hunks() if only is None or h.file_path in only]
    files = [DiffFile(operation="modified", path=h.file_path) for h in hunks]
    return await run_review(
        project_id=_RUN_LINE["project_id"], repo_id=_RUN_LINE["repo_id"], branch=branch,
        incarnation="1", files=supplied_files(files, hunks), hunks=hunks,
        rules=_rules(_A, _B), reviewer=_RUN_REVIEWER, overlay=_RUN_OVERLAY,
        stored=stored or {}, judge=judge, allow_reuse=True,
        units_per_call=MAX_UNITS_PER_CALL, tree=_RUN_OVERLAY,
        second_pass=second_pass, whole_change=whole_change,
    )


async def _written(repo: Neo4jRepository, report: RunReport, branch: str) -> None:
    outcome = await GraphReviewStateWriter(_Stub(repo)).store(  # type: ignore[arg-type]
        project_id=_RUN_LINE["project_id"], repo_id=_RUN_LINE["repo_id"], branch=branch,
        nodes=report.nodes, retire=report.retirement,
    )
    assert outcome.stored, outcome.reason


async def _rerun(repo: Neo4jRepository, branch: str) -> tuple[RunReport, _Judge]:
    """The next run of the line, on objects the first run never touched."""
    stored = await GraphReviewStateReader(_Stub(repo)).read_unit_results(  # type: ignore[arg-type]
        project_id=_RUN_LINE["project_id"], repo_id=_RUN_LINE["repo_id"], branch=branch,
    )
    judge = _judging(_PLACED)
    return await _run_on(branch, judge=judge, stored=stored, second_pass=_Pass()), judge


def _judged(judge: _Judge) -> set[str]:
    return {unit.path for group in judge.asked for unit in group.units}


@pytest.mark.integration
@pytest.mark.asyncio
class TestAVerdictIsReusedOnlyWhenFinal:
    async def test_a_finding_the_second_pass_did_not_confirm_brings_its_unit_back(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _line(graph_repo, "feat/x")
        await _written(graph_repo, await _run_on(
            "feat/x", judge=_judging(_PLACED), second_pass=_Refusing()), "feat/x")

        second, judge = await _rerun(graph_repo, "feat/x")

        assert _judged(judge) == {_A}
        assert dict(second.coverage.rechecked_because) == {UNCONFIRMED_BY_SECOND_PASS: 1}

    @pytest.mark.parametrize("confirmed", ["performed", "skipped"])
    async def test_a_confirmed_or_unjudgeable_finding_leaves_its_unit_reused(
        self, graph_repo: Neo4jRepository, confirmed: str,
    ) -> None:
        await _line(graph_repo, "feat/x")
        await _written(graph_repo, await _run_on(
            "feat/x", judge=_judging(_PLACED),
            second_pass=_Pass() if confirmed == "performed" else None,
        ), "feat/x")

        second, judge = await _rerun(graph_repo, "feat/x")

        assert judge.asked == [], f"a {confirmed} finding's unit must be reused"
        assert second.coverage.reused == 2

    async def test_a_finding_a_person_marked_leaves_its_unit_reused(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _line(graph_repo, "feat/x")
        first = await _run_on("feat/x", judge=_judging(_PLACED), second_pass=_Refusing())
        await _written(graph_repo, first, "feat/x")
        [finding] = [n for n in first.nodes if n.label == FINDING_LABEL]
        mark = await GraphReviewDismissals(_Stub(graph_repo)).dismiss(  # type: ignore[arg-type]
            project_id=_RUN_LINE["project_id"], repo_id=_RUN_LINE["repo_id"], branch="feat/x",
            fingerprint=finding.properties["fingerprint"], user_id="u1", user_name="A Person",
        )
        assert mark is not None, "the control: the mark was written"

        _, judge = await _rerun(graph_repo, "feat/x")

        assert judge.asked == []

    async def test_another_lines_unconfirmed_finding_is_not_this_lines(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The same paths on another branch: its findings live in another overlay scope."""
        for branch in ("feat/x", "feat/y"):
            await _line(graph_repo, branch)
        await _written(graph_repo, await _run_on(
            "feat/x", judge=_judging(_PLACED), second_pass=_Pass()), "feat/x")
        await _written(graph_repo, await _run_on(
            "feat/y", judge=_judging(_PLACED), second_pass=_Refusing()), "feat/y")

        _, on_x = await _rerun(graph_repo, "feat/x")
        _, on_y = await _rerun(graph_repo, "feat/y")

        assert on_x.asked == [], "feat/y's unconfirmed finding reached feat/x"
        assert _judged(on_y) == {_A}, "the control: on its own line it does bring the unit back"


@pytest.mark.integration
@pytest.mark.asyncio
class TestARetryThatDoesNotRaiseTheFindingAgainRetiresIt:
    """Measured live 2026-09-27, PROJ-10387 on the stand's big-crm mirror, after ADR-170 went in.

    The unit whose finding the second pass never confirmed went back to the reviewer (reused 23,
    checked 1, reason named) — and the reviewer did not raise the finding again. The finding
    stayed in the graph, still `not_performed`: the retirement stood it behind its verdict, and a
    unit judged again under unchanged inputs has the SAME verdict id. So the next run would have
    sent the unit back again, and every run after it: a retry that never converges.
    """

    @pytest.mark.parametrize("raised", [_PLACED, _UNPLACED], ids=["one unit", "two units"])
    async def test_the_finding_is_retired_and_the_next_run_asks_nothing(
        self, graph_repo: Neo4jRepository, raised: tuple[str, str, str],
    ) -> None:
        await _line(graph_repo, "feat/x")
        await _written(graph_repo, await _run_on(
            "feat/x", judge=_judging(raised), second_pass=_Refusing()), "feat/x")

        stored = await GraphReviewStateReader(_Stub(graph_repo)).read_unit_results(  # type: ignore[arg-type]
            project_id=_RUN_LINE["project_id"], repo_id=_RUN_LINE["repo_id"], branch="feat/x",
        )
        silent = _Judge()
        retry = await _run_on("feat/x", judge=silent, stored=stored, second_pass=_Pass())
        assert silent.asked, "the control: the unit went back to the reviewer"
        await _written(graph_repo, retry, "feat/x")

        left = await graph_repo.query(
            "MATCH (f:Finding {source_kind: 'model'}) RETURN count(f) AS n",
        )
        assert left[0]["n"] == 0, (
            "the reviewer judged the unit again and did not raise the finding; it is not the "
            "unit's word any more"
        )
        _, after = await _rerun(graph_repo, "feat/x")
        assert after.asked == [], "the run after the retry must have nothing left to do"


#: The shape a finding written before ADR-156 has in the graph — the one the stand holds, not one
#: typed for this file. The stamp, `review_units` and `review_verdicts` arrived in one change
#: (b5a747d3), so a node from before it carries none of the three.
_BEFORE_STAMPS = "MATCH (f:Finding {source_kind: 'model'}) REMOVE f.second_pass, f.review_units, f.review_verdicts"


@pytest.mark.integration
@pytest.mark.asyncio
class TestAFindingStoredBeforeStampsExistedIsJudgedOnce:
    """Nobody knows whether its second pass ran, so its unit goes back to the reviewer once.

    Measured 2026-09-27 on the stand, read-only::

        MATCH (f:Finding {source_kind: 'model'})
        RETURN coalesce(f.second_pass, '') AS stamp, coalesce(f.review_units, '') <> '' AS has_units,
               coalesce(f.review_verdicts, '') <> '' AS has_verdicts,
               coalesce(f.file_path, '') <> '' AS placed, count(*) AS n

        ""           no units  no verdicts  placed         33
        ""           no units  no verdicts  placed nowhere 12
        "performed"  units     verdicts     placed       4330   <- the control: the columns are read

    Not one stamp-less finding carries `review_units`. The first version of this test removed the
    stamp alone and kept them — a state no writer ever produced — and on it a read of
    `review_units` alone looked right while missing all 45. Such a finding names its unit only by
    the file it is PLACED in, which is the rule the retirement already applied to it.
    """

    @pytest.mark.parametrize("raised_again", [True, False], ids=["raised again", "not raised again"])
    async def test_its_unit_comes_back_once_and_the_line_converges(
        self, graph_repo: Neo4jRepository, raised_again: bool,
    ) -> None:
        await _line(graph_repo, "feat/x")
        await _written(graph_repo, await _run_on(
            "feat/x", judge=_judging(_PLACED), second_pass=_Pass()), "feat/x")
        await graph_repo.query(_BEFORE_STAMPS)

        stored = await GraphReviewStateReader(_Stub(graph_repo)).read_unit_results(  # type: ignore[arg-type]
            project_id=_RUN_LINE["project_id"], repo_id=_RUN_LINE["repo_id"], branch="feat/x",
        )
        judge = _judging(_PLACED) if raised_again else _Judge()
        retry = await _run_on("feat/x", judge=judge, stored=stored, second_pass=_Pass())

        assert _judged(judge) == {_A}, "the file the finding is placed in goes back to the reviewer"
        assert dict(retry.coverage.rechecked_because) == {UNCONFIRMED_BY_SECOND_PASS: 1}
        await _written(graph_repo, retry, "feat/x")
        left = await graph_repo.query(
            "MATCH (f:Finding {source_kind: 'model'}) RETURN f.second_pass AS stamp",
        )
        assert [row["stamp"] for row in left] == (["performed"] if raised_again else []), (
            "raised again, it is stamped like any finding; not raised, it is retired"
        )
        _, after = await _rerun(graph_repo, "feat/x")
        assert after.asked == [], "judged ONCE: the run after asks nothing"

    async def test_one_placed_nowhere_names_no_unit_and_stays(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The limit, pinned rather than implied: 12 of the stand's 45 are placed nowhere.

        Before ADR-156 nothing recorded which call raised a finding placed nowhere, so it names no
        unit: no run judges it again and none retires it (ADR-156 states the retirement half).
        """
        await _line(graph_repo, "feat/x")
        await _written(graph_repo, await _run_on(
            "feat/x", judge=_judging(_UNPLACED), second_pass=_Pass()), "feat/x")
        await graph_repo.query(_BEFORE_STAMPS)

        _, judge = await _rerun(graph_repo, "feat/x")

        assert judge.asked == [], "it names no unit, so no unit comes back"
        left = await graph_repo.query("MATCH (f:Finding {source_kind: 'model'}) RETURN count(f) AS n")
        assert left[0]["n"] == 1, "and nothing retires it"


# --- a review lives as long as the line's change does (ADR-171) ------------------------------


def _scope(branch: str) -> str:
    return branch_overlay_id(_RUN_LINE["project_id"], _RUN_LINE["repo_id"], branch)


async def _unit_paths(repo: Neo4jRepository) -> set[str]:
    rows = await repo.query("MATCH (u:ReviewUnitResult) RETURN u.path AS path")
    return {row["path"] for row in rows}


async def _model_findings(repo: Neo4jRepository) -> int:
    rows = await repo.query("MATCH (f:Finding {source_kind: 'model'}) RETURN count(f) AS n")
    return int(rows[0]["n"])


async def _stored_on(repo: Neo4jRepository, branch: str) -> dict:
    return await GraphReviewStateReader(_Stub(repo)).read_unit_results(  # type: ignore[arg-type]
        project_id=_RUN_LINE["project_id"], repo_id=_RUN_LINE["repo_id"], branch=branch,
    )


@pytest.mark.integration
@pytest.mark.asyncio
class TestAReviewLivesAsLongAsTheLinesChange:
    """Measured 2026-09-27 on the stand: PROJ-10387 — merged, reviewed from its fork point —
    lost all 24 verdicts and its finding to the overlay recompute after the base moved
    (`pruned: 25 by path`), and its state went on reading "covered". The graph's prune judged
    review nodes by the overlay's measure, the base's TIP; the review measures the branch from
    where it left the base. The prune now leaves review nodes alone, and the review retires
    what left the line's change on its own measure.

    Everything here is the production path — run, writer, graph-service's own `BatchUpsert`
    handler, the prune, the reader — with only the model a double.
    """

    async def test_a_merged_line_keeps_its_review_through_the_overlay_prune(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _line(graph_repo, "feat/x")
        await _written(graph_repo, await _run_on(
            "feat/x", judge=_judging(_PLACED), second_pass=_Pass(), whole_change=True,
        ), "feat/x")

        # The recompute of a merged line: none of its files differs from the base's tip.
        await prune_overlay(graph_repo, overlay_id=_scope("feat/x"), keep_paths=[])

        answer = await GraphReviewStateReader(_Stub(graph_repo)).read(  # type: ignore[arg-type]
            project_id=_RUN_LINE["project_id"], repo_id=_RUN_LINE["repo_id"], branch="feat/x",
        )
        assert answer.state is not None, answer.unavailable_reason
        assert [f.judgement for f in answer.state.findings] == [_PLACED[2]], (
            "the page would show the review's state over no findings — a clean review of "
            "nothing"
        )
        second, judge = await _rerun(graph_repo, "feat/x")
        assert judge.asked == [], "every verdict outlived the prune, so nothing is judged again"
        assert second.coverage.reused == 2

    async def test_a_file_that_left_the_change_takes_its_verdict_and_its_finding(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _line(graph_repo, "feat/x")
        await _written(graph_repo, await _run_on(
            "feat/x", judge=_judging(_PLACED), second_pass=_Pass(), whole_change=True,
        ), "feat/x")
        assert await _unit_paths(graph_repo) == {_A, _B}, "the control: both verdicts stored"
        assert await _model_findings(graph_repo) == 1, "the control: the finding in pkg/a.py"

        # The branch reverted pkg/a.py: the line's change is pkg/b.py alone.
        rerun = await _run_on(
            "feat/x", judge=_Judge(), stored=await _stored_on(graph_repo, "feat/x"),
            second_pass=_Pass(), whole_change=True, only=frozenset({_B}),
        )
        await _written(graph_repo, rerun, "feat/x")

        assert await _unit_paths(graph_repo) == {_B}
        assert await _model_findings(graph_repo) == 0, (
            "the finding is about a file the line no longer changes"
        )

    async def test_a_slice_of_the_line_retires_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The discriminating half: the SAME second run, as a caller's diff (I5). pkg/a.py is
        not in the diff, and it is still in the line's change."""
        await _line(graph_repo, "feat/x")
        await _written(graph_repo, await _run_on(
            "feat/x", judge=_judging(_PLACED), second_pass=_Pass(), whole_change=True,
        ), "feat/x")

        rerun = await _run_on(
            "feat/x", judge=_Judge(), stored=await _stored_on(graph_repo, "feat/x"),
            second_pass=_Pass(), whole_change=False, only=frozenset({_B}),
        )
        await _written(graph_repo, rerun, "feat/x")

        assert await _unit_paths(graph_repo) == {_A, _B}
        assert await _model_findings(graph_repo) == 1

    async def test_a_finding_placed_nowhere_stays_while_a_unit_of_its_call_remains(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """It is about its CALL — both files — so one of them leaving does not end it."""
        await _line(graph_repo, "feat/x")
        await _written(graph_repo, await _run_on(
            "feat/x", judge=_judging(_UNPLACED), second_pass=_Pass(), whole_change=True,
        ), "feat/x")

        rerun = await _run_on(
            "feat/x", judge=_Judge(), stored=await _stored_on(graph_repo, "feat/x"),
            second_pass=_Pass(), whole_change=True, only=frozenset({_B}),
        )
        await _written(graph_repo, rerun, "feat/x")

        assert await _unit_paths(graph_repo) == {_B}
        assert await _model_findings(graph_repo) == 1

    async def test_a_finding_from_before_verdicts_leaves_with_its_file(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A finding written before ADR-156 carries no verdicts, so no verdict can take it
        along; the file it is PLACED in is its unit (`FINDING_UNITS`), and the third rule
        reads that."""
        await _line(graph_repo, "feat/x")
        await _written(graph_repo, await _run_on(
            "feat/x", judge=_judging(_PLACED), second_pass=_Pass(), whole_change=True,
        ), "feat/x")
        await graph_repo.query(_BEFORE_STAMPS)

        rerun = await _run_on(
            "feat/x", judge=_Judge(), stored=await _stored_on(graph_repo, "feat/x"),
            second_pass=_Pass(), whole_change=True, only=frozenset({_B}),
        )
        await _written(graph_repo, rerun, "feat/x")

        assert await _model_findings(graph_repo) == 0

    async def test_another_lines_review_is_not_this_lines_change(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The same paths on another branch live in another overlay scope."""
        for branch in ("feat/x", "feat/y"):
            await _line(graph_repo, branch)
            await _written(graph_repo, await _run_on(
                branch, judge=_judging(_PLACED), second_pass=_Pass(), whole_change=True,
            ), branch)

        rerun = await _run_on(
            "feat/x", judge=_Judge(), stored=await _stored_on(graph_repo, "feat/x"),
            second_pass=_Pass(), whole_change=True, only=frozenset({_B}),
        )
        await _written(graph_repo, rerun, "feat/x")

        on_y = await graph_repo.query(
            "MATCH (u:ReviewUnitResult {project_id: $scope}) RETURN u.path AS path",
            scope=_scope("feat/y"),
        )
        assert {row["path"] for row in on_y} == {_A, _B}
        assert await _model_findings(graph_repo) == 1, "feat/y's finding is feat/y's"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_ten_times_the_largest_change_retires_exactly_what_left(
    graph_repo: Neo4jRepository,
) -> None:
    """The retirement's `$change` and its population both grow with the change: big-crm's
    largest review measured 270 files (`tests/scale_profile.py`), so this runs 2 700 stored
    verdicts against a change that kept half of them."""
    files = BIG_CRM.review_files * HEADROOM
    paths = [f"mod{i // 30}/pkg{i % 30}/file{i}.py" for i in range(files)]
    units = select_units([DiffFile(operation="modified", path=p) for p in paths])
    await _a_completed_run(graph_repo, _prints(units), units)
    kept = frozenset(paths[: files // 2])

    still = tuple(u for u in units if u.key.path in kept)
    ledger = Ledger(still)
    for unit in still:
        ledger.record(unit.key, Outcome.REUSED)
    nodes = compose_run(**_LINE, incarnation="1", ledger=ledger, fingerprints=_prints(still),
                        reach=None)
    outcome = await GraphReviewStateWriter(_Stub(graph_repo)).store(  # type: ignore[arg-type]
        **_LINE, nodes=nodes,
        retire=FindingRetirement(
            incarnation="1", rejudged=frozenset(), keep=frozenset(), change=kept,
        ),
    )

    assert outcome.stored and not outcome.retire_reason, outcome.retire_reason
    assert outcome.departed == files - len(kept)
    assert await _unit_paths(graph_repo) == set(kept)
