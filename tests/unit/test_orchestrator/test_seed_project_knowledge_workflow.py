"""The seed finally has a caller, and it walks a PROJECT (audit AF-3).

Run against a real time-skipping Temporal environment with fake activities registered under
the real names, like the other workflow tests here. The activities are proven elsewhere; what
is left is what the workflows DECIDE.

Two things are being fixed at once, and both show up here:

* the seed had no starter at all — registered in the worker, startable only by hand in
  Temporal, so a project connected on Monday still had an empty base on Friday;
* it took ONE repository, while a project has been a container of 0..N of them since ADR-046.
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest
from orchestrator_service.activities.seed_knowledge_from_history import (
    HISTORY_TRUNCATED,
    SeedInput,
    seed_knowledge_from_history,
)
from orchestrator_service.activities.seed_runs import (
    RepositorySeedTarget,
    SeedRunReport,
    SeedTargets,
)
from orchestrator_service.workflow_ids import seed_workflow_id
from orchestrator_service.workflows.seed_knowledge_sweep import (
    SeedKnowledgeSweepInput,
    SeedKnowledgeSweepWorkflow,
)
from orchestrator_service.workflows.seed_project_knowledge import (
    COVERAGE_UNKNOWN,
    SeedProjectKnowledgeInput,
    SeedProjectKnowledgeWorkflow,
    seed_history_coverage,
    seed_run_status,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-knowledge-seed"

PID = "11111111-1111-1111-1111-111111111111"
PID_B = "22222222-2222-2222-2222-222222222222"
REPO_A = "aaaaaaaa-0000-0000-0000-000000000000"
REPO_B = "bbbbbbbb-0000-0000-0000-000000000000"
REPO_C = "cccccccc-0000-0000-0000-000000000000"

_targets: list[SeedTargets] = []
_seeded: list[SeedInput] = []
_journalled: list[SeedRunReport] = []
_reports: dict[str, dict[str, Any]] = {}
_blow_up_on: set[str] = set()


def producer_report(
    *, mrs: list[Any] | None = None, outage: bool = False, already: int = 0, cap: int = 0,
) -> dict[str, Any]:
    """The report the REAL activity emits for this case — never a hand-written stand-in.

    A fixture invented beside the workflow cannot contradict its author's belief about
    what the activity returns, and that is precisely how the empty-history control below
    passed while production journalled every empty history as `failed`: the fixture
    omitted the `reason` key the producer sets on that path, so it exercised a shape the
    activity has never once produced. 21 repositories were re-swept daily for eleven days.
    """
    async def list_mrs(_inp: SeedInput) -> list[Any]:
        if outage:
            msg = "forge unreachable"
            raise RuntimeError(msg)
        return list(mrs or [])

    seen = 0

    async def capture(_inp: SeedInput, _mr: Any) -> dict[str, Any]:  # noqa: ANN401
        nonlocal seen
        seen += 1
        # The LAST `already` merge requests report the work-reference slot as taken, so the
        # report's two counts differ — a fixture where they coincide cannot show a workflow
        # that sums the wrong one.
        if seen > len(list(mrs or [])) - already:
            return {"captured": False, "already_captured": True, "anchored_now": 0}
        return {"captured": True}

    return asyncio.run(
        seed_knowledge_from_history(
            SeedInput(
                project_id=PID, user_id="u", provider="gitlab", provider_repo_id="1",
                max_mrs=cap,
            ),
            list_mrs=list_mrs,
            capture=capture,
        ),
    )


#: Computed ONCE, at import, because `asyncio.run` refuses to nest and both the fake
#: activity and the async tests already run inside a loop.
REPORT_EMPTY_HISTORY = producer_report(mrs=[])
REPORT_OUTAGE = producer_report(outage=True)
REPORT_CAPTURED = producer_report(mrs=[object(), object(), object()], already=1)
#: A page one row past its cap — the ONLY evidence of truncation the forge listing can give
#: (it asks for `cap + 1`). Built through the producer for the same reason as its siblings.
REPORT_TRUNCATED = producer_report(mrs=[object(), object(), object()], cap=2)


@activity.defn(name="list_repositories_to_seed")
async def fake_list(project_id: str, include_seeded: bool) -> SeedTargets:  # noqa: FBT001
    del project_id, include_seeded
    return _targets[0]


@activity.defn(name="seed_knowledge_from_history_activity")
async def fake_seed(inp: SeedInput) -> dict[str, Any]:
    _seeded.append(inp)
    if inp.repository_id in _blow_up_on:
        raise RuntimeError("forge exploded")
    return _reports.get(inp.repository_id, dict(REPORT_CAPTURED))


@activity.defn(name="record_seed_run")
async def fake_journal(report: SeedRunReport) -> bool:
    _journalled.append(report)
    return True


@pytest.fixture(autouse=True)
def _reset() -> None:
    _targets.clear()
    _seeded.clear()
    _journalled.clear()
    _reports.clear()
    _blow_up_on.clear()


def _target(repo_id: str, *, owner: str = "owner-1", project: str = PID, name: str = "api"):
    return RepositorySeedTarget(
        project_id=project,
        repository_id=repo_id,
        provider="gitlab",
        provider_repo_id=f"forge-{repo_id[:4]}",
        repository_name=name,
        owner_id=owner,
    )


async def _run(inp: SeedProjectKnowledgeInput | None = None) -> Any:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[SeedProjectKnowledgeWorkflow],
            activities=[fake_list, fake_seed, fake_journal],
        )
        async with worker:
            return await env.client.execute_workflow(
                SeedProjectKnowledgeWorkflow.run,
                inp or SeedProjectKnowledgeInput(project_id=PID),
                id=seed_workflow_id(PID),
                task_queue=QUEUE,
            )


@pytest.mark.asyncio
class TestItWalksEveryRepositoryOfTheProject:
    async def test_two_repositories_are_both_seeded(self) -> None:
        """The half of AF-3 the audit names: `SeedInput` was single-repo."""
        _targets.append(SeedTargets(targets=[
            _target(REPO_A, name="api"), _target(REPO_B, name="web"),
        ]))

        result = await _run()

        assert [s.repository_id for s in _seeded] == [REPO_A, REPO_B]
        assert result.repositories == 2
        assert result.captured == 4
        assert result.already_captured == 2

    async def test_each_repository_is_seeded_under_the_project_owner(self) -> None:
        """Merge requests are listed under the OWNER's forge token (ADR-024 §3)."""
        _targets.append(SeedTargets(targets=[_target(REPO_A, owner="owner-7")]))

        await _run(SeedProjectKnowledgeInput(project_id=PID, user_id="clicker-9"))

        assert _seeded[0].user_id == "owner-7", "the clicker's identity was used instead"

    async def test_each_repository_gets_its_own_journal_row(self) -> None:
        _targets.append(SeedTargets(targets=[_target(REPO_A), _target(REPO_B)]))

        await _run()

        assert [j.repository_id for j in _journalled] == [REPO_A, REPO_B]
        assert {j.status for j in _journalled} == {"succeeded"}


@pytest.mark.asyncio
class TestOneRepositoryNeverCostsTheOthers:
    async def test_a_blown_up_repository_is_isolated_and_journalled_as_failed(self) -> None:
        _targets.append(SeedTargets(targets=[_target(REPO_A), _target(REPO_B, name="web")]))
        _blow_up_on.add(REPO_A)

        result = await _run()

        assert [s.repository_id for s in _seeded].count(REPO_B) == 1, (
            "the second repository was abandoned after the first failed"
        )
        assert result.captured == 2, "the surviving repository's drafts were lost"
        assert any("api" in e for e in result.errors)
        failed = [j for j in _journalled if j.repository_id == REPO_A]
        assert failed and failed[0].status == "failed"

    async def test_a_reported_outage_is_not_journalled_as_success(self) -> None:
        """The trap this guards: the activity NEVER raises.

        A forge outage comes back as a report carrying its reason, which looks exactly like a
        clean run over an empty history — zeros everywhere. Recording that as `succeeded`
        would drop the repository out of the sweep's eligibility JOIN forever on the strength
        of a run that read nothing at all.
        """
        _targets.append(SeedTargets(targets=[_target(REPO_A)]))
        _reports[REPO_A] = dict(REPORT_OUTAGE)

        result = await _run()

        assert _journalled[0].status == "failed"
        assert "forge unreachable" in _journalled[0].reason
        assert result.errors

    async def test_an_empty_history_is_a_success(self) -> None:
        """The control case for the one above — otherwise it only proves zeros fail.

        A repository with no merged merge requests in the window has been covered. Marking it
        failed would make the sweep re-walk it every day forever.
        """
        _targets.append(SeedTargets(targets=[_target(REPO_A)]))
        _reports[REPO_A] = dict(REPORT_EMPTY_HISTORY)

        await _run()

        assert _journalled[0].status == "succeeded"
        assert "no merged merge requests" in _journalled[0].reason, (
            "the producer DOES set a reason on an empty history — a fixture without one "
            "tests a shape that never reaches this workflow"
        )


@pytest.mark.asyncio
class TestWhatCannotBeSeededIsNamed:
    async def test_a_repository_with_no_owner_is_named_not_silently_skipped(self) -> None:
        """No forge identity means no token to list merge requests with.

        Retrying learns the same thing tomorrow, so it is not an error — but an operator whose
        base stays empty has to be able to find out why.
        """
        _targets.append(SeedTargets(targets=[_target(REPO_A, owner="", name="api")]))

        result = await _run()

        assert result.without_identity == ["api"]
        assert _seeded == [], "a repository with no identity was walked anyway"
        assert result.repositories == 0

    async def test_a_repository_with_no_forge_needs_no_forge_identity(self) -> None:
        """THE DISCRIMINATING INPUT, and its control is the test directly above.

        A forge identity buys exactly one thing on this path — a token to LIST MERGE REQUESTS
        with. `user_id` reaches two calls, both of them forge calls, and the ticket resolver
        keys on the PROJECT. So a repository whose history is read from its own clone is
        seedable with no owner, and naming it `without_identity` would be the product declining
        work it can do — silently, since that list reads as an explanation rather than a refusal.

        Built only from the forge case, a test here is green against a guard that refuses
        everything ownerless: the two cases differ in the answer, not in the shape.
        """
        _targets.append(SeedTargets(targets=[
            RepositorySeedTarget(
                project_id=PID, repository_id=REPO_A, provider="local",
                provider_repo_id="", repository_name="northwind-dwh", owner_id="",
            ),
        ]))

        result = await _run()

        assert result.without_identity == [], "a local repository was refused for having no forge"
        assert [s.repository_id for s in _seeded] == [REPO_A]
        assert result.repositories == 1

    async def test_the_repository_name_reaches_the_activity(self) -> None:
        """Behavioural half of the AST gate in `test_the_seed_reads_the_repository_it_was_given`.

        Without the name the activity walks the project's whole clone root and answers from
        whichever sibling replies first — measured on this install at 6 wrong repositories in 50.
        """
        _targets.append(SeedTargets(targets=[_target(REPO_A, name="web")]))

        await _run()

        assert _seeded[0].repo_name == "web"

    async def test_an_unreadable_repository_list_is_reported_not_read_as_empty(self) -> None:
        """"Nothing to seed" and "I could not find out" must not share a shape."""
        _targets.append(SeedTargets(resolved=False, error="state-service unreachable"))

        result = await _run()

        assert result.errors and "state-service unreachable" in result.errors[0]
        assert _seeded == []
        assert _journalled == []


@pytest.mark.asyncio
class TestTheSweepStartsOneChildPerProject:
    """The sweep is what makes the seed reachable without anyone remembering a call site."""

    async def _run_sweep(self) -> Any:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[SeedKnowledgeSweepWorkflow, SeedProjectKnowledgeWorkflow],
                activities=[fake_list, fake_seed, fake_journal],
            )
            async with worker:
                return await env.client.execute_workflow(
                    SeedKnowledgeSweepWorkflow.run,
                    SeedKnowledgeSweepInput(),
                    id="test-knowledge-seed-sweep",
                    task_queue=QUEUE,
                )

    async def test_two_repositories_of_one_project_start_one_child(self) -> None:
        """The child walks the whole project; starting one per repository would duplicate."""
        _targets.append(SeedTargets(targets=[
            _target(REPO_A), _target(REPO_B, name="web"),
        ]))

        result = await self._run_sweep()

        assert result.projects_started == 1
        assert result.repositories_pending == 2

    async def test_repositories_of_two_projects_start_two_children(self) -> None:
        _targets.append(SeedTargets(targets=[
            _target(REPO_A), _target(REPO_B, project=PID_B, name="web"),
        ]))

        result = await self._run_sweep()

        assert result.projects_started == 2

    async def test_an_unreadable_roster_does_not_read_as_a_clean_sweep(self) -> None:
        _targets.append(SeedTargets(resolved=False, error="state-service unreachable"))

        result = await self._run_sweep()

        assert result.projects_started == 0
        assert result.errors and "state-service unreachable" in result.errors[0]

    async def test_a_settled_deployment_starts_nothing(self) -> None:
        """Every repository already seeded drops out of the eligibility JOIN upstream."""
        _targets.append(SeedTargets(targets=[]))

        result = await self._run_sweep()

        assert result.projects_started == 0
        assert result.errors == []


class TestTheStatusIsDecidedByWhatTheProducerActuallyEmits:
    """The gate for the defect this file's own control missed for eleven days.

    `test_an_empty_history_is_a_success` existed, was green, and proved nothing: its
    fixture omitted the `reason` key the activity sets on that path, so it exercised a
    report the producer has never emitted. Live, every empty history was journalled
    `failed` — 209 of 231 journalled failures across 21 repositories, each re-swept daily
    forever, burying 22 genuine OAuth failures under them.

    So these run the REAL producer and judge ITS output. A fixture cannot drift from a
    producer it is derived from.
    """

    def test_the_two_silent_reports_are_classified_apart(self) -> None:
        """The control the pair needs: same zeros, same reason key, OPPOSITE verdicts.

        Without this, both asserting `failed` would satisfy each test on its own and say
        nothing about whether the classifier can tell them apart at all.
        """
        assert seed_run_status(REPORT_EMPTY_HISTORY) == "succeeded"
        assert seed_run_status(REPORT_OUTAGE) == "failed"

    def test_both_silent_reports_carry_a_reason(self) -> None:
        """Why `reason` cannot be the discriminator — stated as a fact about the producer.

        If a future change makes the empty-history report drop its reason, classifying on
        `reason` would start working again by accident and this file's history would read
        as a fix that was never needed.
        """
        assert REPORT_EMPTY_HISTORY["reason"]
        assert REPORT_OUTAGE["reason"]
        assert REPORT_EMPTY_HISTORY["captured"] == REPORT_OUTAGE["captured"] == 0

    def test_a_report_that_says_nothing_about_the_forge_is_a_failure(self) -> None:
        """Fail-closed on an unrecognised shape.

        A wrong `failed` costs one extra sweep; a wrong `succeeded` drops the repository
        out of the eligibility JOIN permanently, on the strength of a run that read
        nothing. That asymmetry is the whole reason the default is this way round.
        """
        assert seed_run_status({}) == "failed"
        assert seed_run_status({"captured": 5}) == "failed"

    def test_a_run_that_captured_something_succeeds(self) -> None:
        """The positive control: the classifier is not simply refusing everything."""
        assert seed_run_status(REPORT_CAPTURED) == "succeeded"
        assert REPORT_CAPTURED["captured"] > 0


class TestCoverageIsAThirdQuestionWithThreeAnswers:
    """`seed_history_coverage`, and why it is not a count (audit AF-71).

    The field it replaced was `skipped_over_cap`, an integer whose name promised a
    quantity. `_list_merged_mrs` asks the forge for `cap + 1`, so the activity can only
    ever see one row past its cap: live, across 251 runs and 41 repositories, the column's
    maximum was 1 — while `huge-crm` had 5 705 merges sitting outside the seed window. The
    journal said "1 merge request left out" and no operator could tell that from two
    hundred.

    Same shape as the `reason` defect above, one field over: a value that cannot express
    "nobody looked" was being written by runs that never reached the forge.
    """

    def test_the_three_reports_get_three_answers(self) -> None:
        """The control, and it is what the pair of assertions below is worth nothing without.

        Each case alone is satisfied by a classifier that answers the same thing every
        time; only the three together show it discriminates.
        """
        assert seed_history_coverage(REPORT_TRUNCATED) is True
        assert seed_history_coverage(REPORT_EMPTY_HISTORY) is False
        assert seed_history_coverage(REPORT_OUTAGE) is COVERAGE_UNKNOWN

    def test_a_run_that_never_reached_the_forge_is_not_read_as_complete(self) -> None:
        """The bit `0` could not say. The producer omits the key; absence is the answer."""
        assert HISTORY_TRUNCATED not in REPORT_OUTAGE
        assert seed_history_coverage({}) is COVERAGE_UNKNOWN
        assert seed_history_coverage({"captured": 5}) is COVERAGE_UNKNOWN

    def test_a_non_boolean_under_the_key_reads_as_unknown_not_as_truth(self) -> None:
        """Fail-closed on a shape nobody produces today.

        An older orchestrator's report carrying the retired integer must not be read as
        `True` by truthiness — a `1` there meant "the page had one row past the cap", and
        a `0` meant nothing at all.
        """
        assert seed_history_coverage({HISTORY_TRUNCATED: 1}) is COVERAGE_UNKNOWN
        assert seed_history_coverage({HISTORY_TRUNCATED: 0}) is COVERAGE_UNKNOWN


@pytest.mark.asyncio
class TestTheJournalAndTheAggregateCarryAllThree:
    async def test_each_repository_journals_its_own_coverage_answer(self) -> None:
        _targets.append(SeedTargets(targets=[
            _target(REPO_A), _target(REPO_B, name="web"), _target(REPO_C, name="ops"),
        ]))
        _reports[REPO_A] = dict(REPORT_TRUNCATED)
        _reports[REPO_B] = dict(REPORT_EMPTY_HISTORY)
        _reports[REPO_C] = dict(REPORT_OUTAGE)

        await _run()

        by_repo = {j.repository_id: j.history_truncated for j in _journalled}
        assert by_repo == {REPO_A: True, REPO_B: False, REPO_C: None}

    async def test_the_aggregate_counts_repositories_and_names_the_unknown_ones(
        self,
    ) -> None:
        """Two counters, not a sum.

        Summing per-repository flags into one number would put a merge-request-shaped
        quantity back on the screen — the thing AF-71 removed. And a repository whose
        coverage could not be judged is its own count: folding it into "not truncated"
        asserts complete coverage for a run that enumerated nothing.
        """
        _targets.append(SeedTargets(targets=[
            _target(REPO_A), _target(REPO_B, name="web"), _target(REPO_C, name="ops"),
        ]))
        _reports[REPO_A] = dict(REPORT_TRUNCATED)
        _reports[REPO_B] = dict(REPORT_EMPTY_HISTORY)
        _reports[REPO_C] = dict(REPORT_OUTAGE)

        result = await _run()

        assert result.repositories_truncated == 1
        assert result.repositories_coverage_unknown == 1
