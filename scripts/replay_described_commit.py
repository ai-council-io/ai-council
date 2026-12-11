"""The replay pair of the analysis's last graph write — the commit a base line describes (KR-66).

A module of `gen-replay-history.py`, which stands at its recorded size: the two scenarios, the
activities they add, and the check that each recorded history is the one its name says.

``multirepo-full-v4`` — a repos-mode analysis whose repositories were read at a commit; this tree
tells the graph that commit after the vectors and before the completion event, behind the patch
``base-line-described-commit``. The history must hold the marker AND the activity.

``multirepo-full-v4-in-flight`` — the same run by code from BEFORE the step: the start commits are
there, the marker and the activity are not. It is the half that goes red when the step leaves its
patch, and it can only be recorded from a tree without the step::

    B=<a copy of services/orchestrator/src without the step>
    PYTHONPATH="$B" uv run python scripts/gen-replay-history.py \\
        --scenario multirepo-full-v4-in-flight \\
        --out tests/unit/test_orchestrator/replay_histories/analyze_multirepo_start_commits_in_flight.json

Every older analyze fixture was recorded with no start commit, so none of them reaches the step:
without this pair the patch is pinned by nothing.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from temporalio import activity

if TYPE_CHECKING:
    from collections.abc import Callable

SCENARIO = "multirepo-full-v4"
IN_FLIGHT = "multirepo-full-v4-in-flight"
SCENARIOS = (SCENARIO, IN_FLIGHT)

#: The commit every repository of the two scenarios is read at.
START_COMMIT = "d" * 40

#: Spelled here, not imported: the in-flight history is recorded from a tree that has no such name.
_PATCH = "base-line-described-commit"
_ACTIVITY = "record_described_commits"
#: The only activities an analysis runs after its last graph write: the job's mark and the event.
_WHAT_ENDS_A_JOB = {"update_job_progress", "publish_event"}


@activity.defn(name=_ACTIVITY)
async def fake_record_described_commits(project_id: str, commits: dict[str, str]) -> dict[str, Any]:
    return {"recorded_repo_ids": sorted(commits), "without_base_line": []}


def _prepare_at_a_commit(plain: Callable[[], Callable[..., Any]]) -> Callable[..., object]:
    """The generator's own preparation fake, with every repository read at `START_COMMIT`."""
    prepare = plain()

    @activity.defn(name="prepare_project_root")
    async def fake_prepare_project_root(
        project_id: str, specs: list[dict[str, str]], project_name: str,
    ) -> object:
        result = await prepare(project_id, specs, project_name)
        for repo in result.repos:
            repo.commit_sha = START_COMMIT
        return result

    return fake_prepare_project_root


def prepare_fakes(scenario: str, plain: Callable[[], Callable[..., Any]]) -> list[Callable[..., object]]:
    """The preparation fake of a repos-mode scenario, and what else this pair's worker registers."""
    if scenario not in SCENARIOS:
        return [plain()]
    return [_prepare_at_a_commit(plain), fake_record_described_commits]


def check(
    scenario: str,
    history: Any,  # noqa: ANN401 — a temporalio WorkflowHistory
    carries_marker: Callable[[Any, str], bool],
    mentions: Callable[[Any, str], bool],
) -> None:
    """Refuse to write a history that is not the half of the pair its scenario names."""
    if scenario not in SCENARIOS:
        return
    scheduled = [
        event["activityTaskScheduledEventAttributes"]["activityType"]["name"]
        for event in history.to_json_dict().get("events", [])
        if "activityTaskScheduledEventAttributes" in event
    ]
    marked, told = carries_marker(history, _PATCH), _ACTIVITY in scheduled
    print(f"described_commit_marker={marked} described_commit_recorded={told}", file=sys.stderr)
    if not mentions(history, START_COMMIT):
        raise SystemExit(
            "the prepared repositories carry no start commit, so this run never reaches the step "
            "on either side of its patch",
        )
    if scenario == IN_FLIGHT:
        _refuse_a_run_that_took_the_step(marked=marked, told=told)
    else:
        _refuse_a_run_without_the_step(scheduled, marked=marked, told=told)


def _refuse_a_run_that_took_the_step(*, marked: bool, told: bool) -> None:
    if marked or told:
        raise SystemExit(
            "this code already tells the graph the commit it read, so the run is NOT an in-flight "
            "history: point PYTHONPATH at a tree from before the step (see this module's docstring)",
        )


def _refuse_a_run_without_the_step(scheduled: list[str], *, marked: bool, told: bool) -> None:
    if not (marked and told):
        raise SystemExit(
            f"this code does not produce the described-commit history: marker "
            f"{'present' if marked else 'absent'}, activity {'scheduled' if told else 'not scheduled'}",
        )
    after = scheduled[scheduled.index(_ACTIVITY) + 1:]
    if "vectorize_project" not in scheduled or not set(after) <= _WHAT_ENDS_A_JOB or after[-1:] != ["publish_event"]:
        raise SystemExit(
            f"the commit must be recorded after the vectors, with only the job's completion after it, "
            f"got {after} after it",
        )
