"""The assembly, on the two reads that can fail and must fail differently.

`ReviewRunner` fetches what `run_review` takes as arguments. Almost all of it is
delegation; what it decides is what happens when a READ fails, and the two reads
must not be treated alike:

    a rule set        -> per PATH. One unreadable set refuses those units'
                         fingerprints and the rest of the line proceeds
    stored results    -> per LINE. A failure means reuse cannot be decided, and
                         the honest answer is to turn reuse OFF rather than to
                         pretend nothing was stored

The second is the load-bearing one, and both plausible alternatives are wrong: an
empty map on failure re-does the whole line and reports it as first-time work,
which is the exact defect `read_unit_results` raises to prevent; raising loses the
run entirely over a read whose only purpose was to make it cheaper.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest
from ai_council_shared.agent_job_contract import (
    REVIEW_FINDINGS_KEY,
    ReviewGroupInput,
)
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from review_service.domain.anchoring import Hunk
from review_service.domain.persist import StoredResult
from review_service.domain.run import GroupJudgement
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    ReviewerIdentity,
    RuleIdentity,
    supplied_files,
)
from review_service.graph_writer import StoreOutcome
from review_service.rules_reader import DeliveredRule, RuleSet
from review_service.runner import REUSE_UNAVAILABLE, Material, ReviewRunner

_LINE = {"project_id": "pid", "repo_id": "repo", "branch": "feat/x"}
_REVIEWER = ReviewerIdentity(reviewer_class="review", prompt_text="judge it")
_OVERLAY = OverlayWatermark(tip_sha="tip", base_sha="base")


def _material(*paths: str) -> Material:
    """Built the way the supplied-diff servicer builds it, hunks first.

    `supplied_files` is what fills `material_id` / `has_material` on this road,
    and a hand-built `DiffFile` carries neither — every unit here would be waived
    for having nothing to read, and this file's subject is the READ of stored
    results, which a waived run never reaches.
    """
    hunks = [Hunk(file_path=p, new_start=1, lines=(" a", "+b")) for p in paths]
    return Material(
        files=supplied_files(
            [DiffFile(operation="modified", path=p) for p in paths], hunks,
        ),
        hunks=hunks,
    )


class _Rules:
    def __init__(self, *, unreadable: set[str] | None = None) -> None:
        self._unreadable = unreadable or set()
        self.asked: list[list[str]] = []

    async def rules_for(
        self, *, project_id: str, repo_id: str, branch: str, paths: list[str],
    ) -> dict[str, RuleSet]:
        self.asked.append(list(paths))
        return {
            p: RuleSet(path=p, rules=None, reason="graph-service refused")
            if p in self._unreadable else
            RuleSet(path=p, rules=(DeliveredRule(
                identity=RuleIdentity(fqn="c/x", content_hash="h"), text="a rule",
            ),))
            for p in paths
        }


class _Results:
    def __init__(self, stored: dict[str, StoredResult] | Exception) -> None:
        self._stored = stored

    async def read_unit_results(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> dict[str, StoredResult]:
        if isinstance(self._stored, Exception):
            raise self._stored
        return self._stored


class _Writer:
    def __init__(self, outcome: StoreOutcome | None = None) -> None:
        self._outcome = outcome
        self.nodes: list[object] = []

    async def store(
        self, *, project_id: str, repo_id: str, branch: str, nodes: object,
        retire: object = None,
    ) -> StoreOutcome:
        self.nodes = list(nodes)  # type: ignore[arg-type]
        return self._outcome or StoreOutcome(
            requested=len(self.nodes), written=len(self.nodes),
        )


async def _clean_judge(
    groups: Sequence[ReviewGroupInput],
    *,
    address: ReviewMaterialAddress,
    rules_project_id: str = "",
) -> Sequence[GroupJudgement]:
    """Accepts the address and ignores it: this file is about the READ.

    Ignoring is not the same as not receiving. `ReviewRunner` binds the address
    into every dispatch, so a fake without the parameter would fail to be called
    at all — and the degradation these tests assert would look like a judge that
    answered nothing.
    """
    return [
        GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: []})) for _ in groups
    ]


def _runner(
    *, rules: _Rules | None = None, results: _Results | None = None,
    writer: _Writer | None = None,
) -> ReviewRunner:
    return ReviewRunner(
        rules=rules or _Rules(),  # type: ignore[arg-type]
        results=results or _Results({}),  # type: ignore[arg-type]
        writer=writer or _Writer(),  # type: ignore[arg-type]
        judge=_clean_judge,
        model=_REVIEWER.reviewer_class,
        language="en",
    )


# --- the load-bearing failure -------------------------------------------------


@pytest.mark.asyncio
async def test_an_unreadable_stored_map_turns_reuse_off_and_says_so() -> None:
    """Not an empty map, and not a dead run.

    An empty map would make every unit look unreviewed, so the run would re-do the
    whole line and report it as first-time work — the exact silence
    `read_unit_results` raises to prevent. Turning reuse OFF does the same work
    and leaves a named reason on every unit.
    """
    runner = _runner(results=_Results(RuntimeError("neo4j is down")))

    outcome = await runner.run(
        **_LINE, incarnation="1", material=_material("src/a.py", "src/b.py"),
        overlay=_OVERLAY,
    )

    assert REUSE_UNAVAILABLE in outcome.degraded
    assert "neo4j is down" in outcome.degraded
    assert outcome.report.coverage.reused == 0
    assert outcome.report.coverage.checked == 2
    # The degradation is about COST, not coverage, so it must NOT arrive as
    # truncation: the run finished, and a state node stamped "stopped early" over
    # a complete review is a worse lie than the expense it would explain. This
    # assertion was written expecting `reasons` to carry it and was WRONG —
    # `reasons` counts units that were not reviewed, and here every unit was.
    assert outcome.report.coverage.failed == 0

    # The degradation must NOT arrive as truncation. `truncated` lands on the
    # STATE NODE, so asserting on the verdict alone proves nothing — measured: a
    # mutation passing `degraded` as `truncated` survived a verdict-only check.
    state = [n for n in outcome.report.nodes if not n.properties.get("path")]
    assert len(state) == 1
    assert "truncated" not in state[0].properties, (
        "a complete run was stamped as having stopped early"
    )

    # And the CAUSE of the full price is recorded per unit. Without this the
    # `allow_reuse=not degraded` line is decorative: with an empty stored map,
    # reuse-on and reuse-off produce byte-identical coverage, and a mutation
    # flipping it to True survived.
    assert outcome.report.coverage.rechecked_because == {
        "reuse was not requested for this run": 2,
    }


@pytest.mark.asyncio
async def test_a_healthy_read_reuses_and_reports_no_degradation() -> None:
    """The control. Without it the test above passes for a runner that has simply
    never reused anything."""
    material = _material("src/a.py")
    writer = _Writer()
    first = await _runner(writer=writer).run(
        **_LINE, incarnation="1", material=material, overlay=_OVERLAY,
    )
    stored = {
        n.properties["path"]: StoredResult(  # type: ignore[attr-defined]
            fingerprint=n.properties["fingerprint"],  # type: ignore[attr-defined]
            operation=n.properties["operation"],  # type: ignore[attr-defined]
            outcome=n.properties["outcome"],  # type: ignore[attr-defined]
        )
        for n in first.report.nodes if n.properties.get("path")
    }

    second = await _runner(results=_Results(stored)).run(
        **_LINE, incarnation="1", material=material, overlay=_OVERLAY,
    )

    assert second.degraded == ""
    assert second.report.coverage.reused == 1
    assert second.report.coverage.checked == 0


# --- one unreadable rule set does not take the line down ---------------------


@pytest.mark.asyncio
async def test_one_unreadable_rule_set_costs_its_own_units_only() -> None:
    """Per path, not per line. A convention query that fails for one file must not
    end a review of forty."""
    runner = _runner(rules=_Rules(unreadable={"src/b.py"}))

    outcome = await runner.run(
        **_LINE, incarnation="1", material=_material("src/a.py", "src/b.py"),
        overlay=_OVERLAY,
    )

    assert outcome.report.coverage.checked == 2, "the run stopped over one path"
    # The unreadable one is reviewed and NOT stored: a verdict with no conditions
    # attached is what `decide_reuse` refuses to reuse.
    stored_paths = {
        n.properties.get("path") for n in outcome.report.nodes  # type: ignore[attr-defined]
    }
    assert "src/a.py" in stored_paths
    assert "src/b.py" not in stored_paths


@pytest.mark.asyncio
async def test_the_rules_are_asked_for_the_selected_paths() -> None:
    rules = _Rules()

    await _runner(rules=rules).run(
        **_LINE, incarnation="1", material=_material("src/a.py", "src/b.py"),
        overlay=_OVERLAY,
    )

    assert rules.asked == [["src/a.py", "src/b.py"]]


@pytest.mark.asyncio
async def test_an_empty_change_asks_for_no_rules_at_all() -> None:
    """A run over nothing must not send an empty query to graph-service, and must
    still produce a coverage — `rate` is None over an empty denominator, which is
    the answer, not a zero."""
    rules = _Rules()

    outcome = await _runner(rules=rules).run(
        **_LINE, incarnation="1", material=Material(), overlay=_OVERLAY,
    )

    assert rules.asked == []
    assert outcome.report.coverage.selected == 0
    assert outcome.report.coverage.rate is None


# --- the write is reported, never folded into the coverage -------------------


@pytest.mark.asyncio
async def test_a_failed_write_leaves_the_coverage_intact_and_says_it_did_not_store() -> None:
    """Two different facts. "This run judged everything" and "the next run will
    find it" are answered differently, and a reader acts differently on each — one
    says review the line again, the other says the graph is unreachable."""
    writer = _Writer(StoreOutcome(
        requested=3, written=0, reason="neo4j refused the write",
    ))

    outcome = await _runner(writer=writer).run(
        **_LINE, incarnation="1", material=_material("src/a.py"), overlay=_OVERLAY,
    )

    assert outcome.report.coverage.checked == 1, "a write failure changed the verdict"
    assert outcome.stored.stored is False
    assert "neo4j refused" in outcome.stored.reason


@pytest.mark.asyncio
async def test_what_the_run_composed_is_what_the_writer_is_given() -> None:
    """A node dropped between the composer and the write is a unit the next run
    will re-review with nothing saying why."""
    writer = _Writer()

    outcome = await _runner(writer=writer).run(
        **_LINE, incarnation="1", material=_material("src/a.py"), overlay=_OVERLAY,
    )

    assert writer.nodes == list(outcome.report.nodes)
    assert writer.nodes, "nothing was stored for a run that judged a unit"


# --- the transport's reason reaches the READER, not just the judgement -------


@pytest.mark.asyncio
async def test_a_dead_transports_reason_travels_all_the_way_to_the_coverage() -> None:
    """The seam neither side's own tests cover.

    `TemporalGroupJudge` proves it RETURNS a reason; `run_review` proves it
    RECORDS one. Between them is the hop where a verdict computed and dropped
    would look exactly like a verdict delivered — the shape this subsystem has
    now met three times — so the whole path is asserted once, here.

    The reason a person eventually reads is `coverage.reasons`: without it a run
    where nothing could be judged reports units in `failed` with no cause, and
    "the model refused" and "Temporal was unreachable" become one number.
    """
    dead = "the review run could not reach the model: temporal is down"

    async def _dead_transport(
        groups: Sequence[ReviewGroupInput],
        *,
        address: ReviewMaterialAddress,
        rules_project_id: str = "",
    ) -> Sequence[GroupJudgement]:
        return [GroupJudgement(reason=dead) for _ in groups]

    runner = ReviewRunner(
        rules=_Rules(),  # type: ignore[arg-type]
        results=_Results({}),  # type: ignore[arg-type]
        writer=_Writer(),  # type: ignore[arg-type]
        judge=_dead_transport,
        model=_REVIEWER.reviewer_class,
        language="en",
    )

    outcome = await runner.run(
        **_LINE, incarnation="1", material=_material("src/a.py", "src/b.py"),
        overlay=_OVERLAY,
    )

    assert outcome.report.coverage.failed == 2
    assert outcome.report.coverage.checked == 0
    assert outcome.report.coverage.reasons.get(dead) == 2, (
        f"the transport's cause did not reach the reader: "
        f"{dict(outcome.report.coverage.reasons)}"
    )
    # And nothing was stored for units nobody judged — a stored verdict here
    # would be reused later as if the model had answered.
    assert [n.properties.get("path") for n in outcome.report.nodes] == [None]
