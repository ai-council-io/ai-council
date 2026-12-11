"""The supplied-diff RPC, and the three things it must never do.

`RunReview` reconciles a LINE: it reads the line's identity, reads what earlier
runs stored on it, and writes this run back. Source I4 has no line — a diff handed
in through MCP comes with no repository behind it — so all three are absent, and
their absence is the contract rather than a gap.

The doubles here are the point. Each one FAILS the test if it is called at all,
which is the only way to assert "this road does not touch the graph": a double
that merely returned nothing would let a call through and prove the opposite of
what it looks like it proves.

## Why not a flag on `RunReview`

A discriminator inside one message would let the two contracts disagree — the
line road requires a branch and stores what it judged, this one has no branch and
must never claim one — and it would carry a proto3 default, so "nobody said who
measured this" would resolve to "Council did". The RPC name is the provenance,
and a name cannot be left unset.

## The property that outlives the current implementation

Fingerprints already refuse an empty overlay watermark, so `compose_run` would
emit no unit node on this road whatever it did. That is a fact about another
module. The assertion here is that the WRITER is never reached, which stays true
the day fingerprints start resolving without a watermark.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest
from ai_council_proto.ai_council.review.v1 import (
    ReviewDiffFile,
    ReviewDiffHunk,
    ReviewSuppliedDiffRequest,
)
from ai_council_shared.agent_job_contract import (
    REVIEW_FINDINGS_KEY,
    ReviewGroupInput,
)
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from grpclib import GRPCError
from review_service.domain.reconcile import (
    SUPPLIED_LIST_HAS_NO_DENOMINATOR,
    UNMEASURABLE,
)
from review_service.domain.review_settings import ReviewSettings
from review_service.domain.run import GroupJudgement
from review_service.domain.unit_identity import ReviewerIdentity, RuleIdentity
from review_service.rules_reader import DeliveredRule, RuleSet
from review_service.runner import ReviewRunner
from review_service.servicer import ReviewServicer

from ._project_settings import NoChoice
from .dispatched_run import completed

_REVIEWER = ReviewerIdentity(reviewer_class="review", prompt_text="judge it")


class _Rules:
    """Answers with one rule per path, and RECORDS the line it was asked about.

    The line is the assertion: this road has no branch, so it must ask for the
    project's base rules. Asking with a branch the caller never supplied would
    mean the runner invented one.
    """

    def __init__(self) -> None:
        self.asked: list[dict[str, object]] = []

    async def rules_for(
        self, *, project_id: str, repo_id: str, branch: str, paths: list[str],
    ) -> dict[str, RuleSet]:
        self.asked.append(
            {"project_id": project_id, "repo_id": repo_id, "branch": branch,
             "paths": list(paths)},
        )
        return {
            p: RuleSet(path=p, rules=(DeliveredRule(
                identity=RuleIdentity(fqn="convention/x", content_hash="h"),
                text="a rule",
            ),))
            for p in paths
        }


class _NoStoredResults:
    async def read_unit_results(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> dict[str, object]:
        raise AssertionError(
            "the supplied-diff road read stored results — there is no line whose "
            "results these could be, and a map read under an empty address would "
            "offer one caller's verdicts to another",
        )


class _NoWriter:
    async def store(
        self, *, project_id: str, repo_id: str, branch: str, nodes: object,
        retire: object = None,
    ) -> object:
        raise AssertionError(
            "the supplied-diff road wrote to the graph — under an empty address, "
            "which claims a line of development that does not exist",
        )


class _NoReader:
    async def read(self, *, project_id: str, repo_id: str, branch: str) -> object:
        raise AssertionError("the supplied-diff road read review state")

    async def read_line_identity(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> object:
        raise AssertionError(
            "the supplied-diff road read a line's identity — there is no line, so "
            "whatever came back would describe somebody else's branch",
        )


def _judge(*, findings: list[dict[str, str]] | None = None) -> object:
    async def judge(
        groups: Sequence[ReviewGroupInput],
        *,
        address: ReviewMaterialAddress,
        rules_project_id: str = "",
    ) -> Sequence[GroupJudgement]:
        return [
            GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: findings or []}))
            for _ in groups
        ]
    return judge


def _servicer(
    *, rules: _Rules | None = None, judge: object | None = None,
) -> ReviewServicer:
    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:
        return ReviewRunner(
            rules=rules or _Rules(),  # type: ignore[arg-type]
            results=_NoStoredResults(),  # type: ignore[arg-type]
            writer=_NoWriter(),  # type: ignore[arg-type]
            judge=judge or _judge(),  # type: ignore[arg-type]
            model=_REVIEWER.reviewer_class,
            language=settings.language,
        )

    return ReviewServicer(project_settings=NoChoice(), reader=_NoReader(), make_runner=make_runner)  # type: ignore[arg-type]


def _request(**overrides: object) -> ReviewSuppliedDiffRequest:
    base: dict[str, object] = {
        "project_id": "pid",
        "files": [ReviewDiffFile(operation="modified", path="src/a.py")],
        "hunks": [ReviewDiffHunk(
            file_path="src/a.py", new_start=1, lines=[" a", "+b"],
        )],
    }
    base.update(overrides)
    return ReviewSuppliedDiffRequest(**base)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_the_road_judges_without_touching_the_line_machinery() -> None:
    """The whole contract in one call: it works, and it reaches nothing.

    Every double above raises, so this passing IS the assertion that no identity
    was read, nothing stored was consulted, and nothing was written.
    """
    servicer = _servicer()
    result = await completed(servicer, await servicer.review_supplied_diff(_request()))

    assert result.coverage is not None
    assert result.coverage.selected == 1
    assert result.coverage.checked == 1


@pytest.mark.asyncio
async def test_the_answer_says_unmeasurable_and_carries_no_rate() -> None:
    """The acceptance criterion of this road, read off the wire.

    A run that judged its one unit would otherwise report `covered` at 100% — the
    strongest claim this service makes, over a file list the caller wrote.
    """
    servicer = _servicer()
    result = await completed(servicer, await servicer.review_supplied_diff(_request()))

    assert result.coverage is not None
    assert result.coverage.verdict == UNMEASURABLE
    assert result.coverage.rate is None
    assert result.coverage.unmeasurable_reason == SUPPLIED_LIST_HAS_NO_DENOMINATOR


@pytest.mark.asyncio
async def test_the_rules_are_asked_for_without_a_line_that_was_never_given() -> None:
    """The runner must not invent an address to read rules under.

    A branch guessed here would resolve overlay-scoped rules for a tree nobody
    measured, and the findings would carry the authority of rules that do not
    apply. Empty is the honest address, and its cost — branch-only rules are
    missed — is declared where the method is read.
    """
    rules = _Rules()
    servicer = _servicer(rules=rules)

    # WAITED for: the rules are asked inside the dispatched work now, so a test
    # that only dispatched would assert on a list the run had not filled yet.
    await completed(servicer, await servicer.review_supplied_diff(_request()))

    assert rules.asked == [
        {"project_id": "pid", "repo_id": "", "branch": "", "paths": ["src/a.py"]},
    ]


@pytest.mark.asyncio
async def test_a_request_with_no_project_is_refused_by_name() -> None:
    """Without a project there is no rulebook, and a review against nothing is not
    a cheaper review — it is a run that cannot find anything and reports it with
    the same empty findings list a clean review uses."""
    with pytest.raises(GRPCError) as caught:
        await _servicer().review_supplied_diff(_request(project_id=""))

    assert "project_id" in str(caught.value.message)


@pytest.mark.asyncio
async def test_a_composed_overlay_scope_is_refused_here_too() -> None:
    """The refusal the two roads share, asserted on the road that was added second.

    An overlay id is DERIVED by this service from project, repo and branch. One
    arriving from outside means the caller composed a scope — and a caller that
    can compose one can address a line it was never granted. The supplied road
    takes its project id from the same callers, so it inherits the same refusal;
    a second copy of the check would be a second answer that drifts.
    """
    scope = "pid::overlay/branch/repo/feat-x"

    with pytest.raises(GRPCError) as caught:
        await _servicer().review_supplied_diff(_request(project_id=scope))

    assert "overlay" in str(caught.value.message)


@pytest.mark.asyncio
async def test_an_installation_with_no_runner_says_so_rather_than_finding_nothing() -> None:
    """"This stand cannot review" must not read as "this diff is clean"."""
    servicer = ReviewServicer(project_settings=NoChoice(), reader=_NoReader(), make_runner=None)  # type: ignore[arg-type]

    handle = await servicer.review_supplied_diff(_request())

    # An EMPTY run id, not a run that starts and fails: the deployment fact is
    # knowable before any work, and a caller handed an id would poll for an
    # answer nobody is producing.
    assert handle.run_id == ""
    assert "without a runner" in handle.unavailable_reason
