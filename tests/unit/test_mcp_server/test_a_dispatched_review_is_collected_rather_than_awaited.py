"""A review is DISPATCHED and then collected, and every state of the collection is honest.

The road this pins exists because of a cap nobody could raise their way out of.
`review_run_budget_seconds` grows with the change, and the SMALLEST possible run was
1590 s when this was pinned (it has only grown since) — and mcp-server's httpx client
carries a 60 s constructor default that no nginx setting reaches, because the hop from
mcp-server to api-gateway bypasses the proxy
entirely. 60 s is 26.5x below the floor. The answer is the FORM: the POST hands back a
handle, and the answer is fetched by a separate cheap read.

That form creates states a synchronous call never had, and each of them is a different
instruction to the reader:

    handle.unavailable_reason   the run NEVER STARTED         ours; nothing was spent
    read FAILED                 it started and broke          carries its own cause
    read UNKNOWN                no record of this id          NOT "never started"
    read RUNNING                the CALLER stopped waiting    the run did not stop
    read COMPLETED              the answer                    the only clean one

Collapsing any pair sends half the readers to the wrong remedy, and two of the
collapses cost a whole second review: `UNKNOWN` read as "never started" pays for one,
and `RUNNING` read as "clean" reports an unreviewed change as reviewed.

**The discriminating input throughout is a run that has NOT finished.** Every assertion
about ordering, derivation and honesty passes on an implementation that polls once and
gives up, provided the first read is already COMPLETED — which is the shape a happy-path
fixture has. So the ceiling is patched tiny and the doubles keep answering `RUNNING`,
because a poll loop is only observable while the thing it polls is still going.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from api_gateway.routes.review import CoverageSchema
from mcp_server.tools import local_review
from mcp_server.tools.branch_anchors import LineUnderReview

#: The one-file change every dispatch here carries. Taken whole from the refusal suite so
#: the material is one `accept_material` actually accepts — a patch this file invented
#: could be refused before the dispatch, and every assertion below would pass on a road
#: that never reached a run.
_PATCH = (
    "diff --git a/app/one.py b/app/one.py\n"
    "--- a/app/one.py\n"
    "+++ b/app/one.py\n"
    "@@ -1,2 +1,3 @@\n"
    " keep\n"
    "+added\n"
    "-removed\n"
)
_NUMSTAT = "1\t1\tapp/one.py\n"
_BASE_SHA = "abc123"

#: Small enough that the real loop finishes in milliseconds, large enough to allow a
#: second read. The loop is driven for real rather than stubbed: the growth, the clamp
#: and the deadline check are what these tests are about.
_TINY_CEILING = 0.05


def _running(run_id: str = "r1") -> dict[str, Any]:
    return {"state": "RUNNING", "run_id": run_id}


#: The reviewer every completed fake run names — not the product default, so a
#: renderer that printed a default instead of reading the run cannot pass.
_REVIEWER = "claude-opus-5-5"


def _completed(
    run_id: str = "r1", findings: list[dict[str, Any]] | None = None,
    reviewer_model: str = _REVIEWER, answered_by: dict[str, int] | None = None,
) -> dict[str, Any]:
    """A finished run, shaped like `ReviewRunResponse` with its nested result.

    The nesting is the point of the first test: `result` lives on the READ, and a
    renderer that looked at the handle would find nothing here to print.
    """
    return {
        "state": "COMPLETED",
        "run_id": run_id,
        "result": {
            # Built BY `CoverageSchema`, so it carries every key the gateway sends —
            # the renderer reads `checked`, and a fake without it describes a run
            # that judged nothing.
            "coverage": CoverageSchema(
                selected=1, reused=0, checked=1, failed=0, waived=0,
                verdict="covered", rate=1.0, reviewer_model=reviewer_model,
                answered_by=answered_by if answered_by is not None else {reviewer_model: 1},
            ).model_dump(),
            "findings": findings if findings is not None else [],
            "stored": True,
            "degraded": "",
            "second_pass": {
                "outcome": "performed",
                "dropped_by_model": 0,
                "dropped_mechanically": 0,
            },
        },
    }


class _Client:
    """A gateway client that dispatches once and answers a scripted read sequence.

    The last scripted read repeats forever, which is what lets a test say "still
    running" without deciding how many times the loop will ask — the count is the
    implementation's business, the state is the contract's.
    """

    def __init__(
        self,
        handle: dict[str, Any],
        reads: list[dict[str, Any]] | None = None,
    ) -> None:
        self._handle = handle
        self._reads = reads or [_completed()]
        self.dispatches: list[dict[str, Any]] = []
        self.polls: list[tuple[str, str]] = []

    async def get_project(self, project_id: str) -> dict[str, Any]:
        # One repository, so the tool selects it without being told — the road
        # under test here is the dispatch and the read, not the choice.
        return {"id": project_id, "repositories": [
            {"id": "repo", "name": "repo", "provider": "gitlab",
             "canonical_url": "https://forge.test/team/repo.git"},
        ]}

    async def resolve_review_bases(
        self, project_id: str, repo_id: str, *, wanted: list[str],
    ) -> dict[str, Any]:
        # Every key `ResolveBasesResponse` declares, so the tool reads what the
        # gateway actually sends rather than what this fake happened to include.
        return {
            "resolvable": list(wanted),
            "unreadable_reason": "",
            "unresolved_reason": "",
            "unaddressable_reason": "",
            "deepened": False,
        }

    async def run_review(
        self,
        project_id: str,
        repo_id: str,
        branch: str,
        *,
        base_sha: str,
        files: list[dict[str, Any]],
        hunks: list[dict[str, Any]],
        truncated: str = "",
    ) -> dict[str, Any]:
        self.dispatches.append(
            {"project_id": project_id, "branch": branch, "files": files},
        )
        return self._handle

    async def get_review_run(self, project_id: str, run_id: str) -> dict[str, Any]:
        self.polls.append((project_id, run_id))
        return self._reads[min(len(self.polls) - 1, len(self._reads) - 1)]


@pytest.fixture
def budget_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Replace the budget with a tiny one, and record what it was asked about.

    Patching it is itself an assertion: a ceiling written as a literal in the tool
    would ignore this, and every "still running" test below would run for the real
    1590 s instead of 50 ms.
    """
    seen: list[int] = []

    def _tiny(groups: int, **_kwargs: object) -> float:
        seen.append(groups)
        return _TINY_CEILING

    monkeypatch.setattr(local_review, "review_poll_ceiling_seconds", _tiny)
    return seen


def _wire(monkeypatch: pytest.MonkeyPatch, client: _Client) -> None:
    monkeypatch.setattr(local_review, "get_client", lambda: client)

    async def _project(_name: str) -> str:
        return "pid"

    async def _line(*_args: object, **_kwargs: object) -> LineUnderReview:
        return LineUnderReview(branch="feat/x")

    monkeypatch.setattr(local_review, "resolve_project", _project)
    monkeypatch.setattr(local_review, "review_branch", _line)


async def _review(client: _Client) -> str:
    """Drive the tool, with a wall-clock bound so a broken loop FAILS rather than hangs.

    Five seconds against a 50 ms ceiling: anything that reaches it is a poll that does
    not stop, and a test that hangs teaches nobody anything.
    """
    return await asyncio.wait_for(
        local_review.review_local_changes(
            project="proj",
            base_sha=_BASE_SHA,
            patch=_PATCH,
            numstat=_NUMSTAT,
        ),
        timeout=5,
    )


@pytest.mark.asyncio
async def test_the_answer_comes_from_the_read_and_not_from_the_dispatch(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """The handle carries no verdict, so a renderer reading it would print none.

    This is the whole shape of the dispatch road in one assertion: the POST returns
    ``{run_id, state, unavailable_reason}`` and the finding lives on the GET.
    """
    finding = {
        "rule": "a-rule",
        "judgement": "this line is wrong",
        "places": [{"file_path": "app/one.py", "line": 2}],
    }
    client = _Client(
        {"run_id": "r1", "state": "RUNNING", "unavailable_reason": ""},
        [_completed(findings=[finding])],
    )
    _wire(monkeypatch, client)

    out = await _review(client)

    assert len(client.dispatches) == 1
    assert client.polls == [("pid", "r1")]
    assert "this line is wrong" in out
    assert "app/one.py:2" in out


@pytest.mark.asyncio
async def test_the_answer_names_the_model_that_reviewed(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """ADR-165: the reviewer is the project's choice, not an argument — so the agent
    learns who judged only from the run, and must be told."""
    client = _Client({"run_id": "r1", "state": "RUNNING", "unavailable_reason": ""})
    _wire(monkeypatch, client)

    out = await _review(client)

    assert f"reviewed by: {_REVIEWER}" in out


@pytest.mark.asyncio
async def test_the_agent_is_told_when_another_model_answered(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """ADR-166: on an installation whose CLI talks to its own gateway, the gateway can
    answer under the chosen id. The agent reads this review and acts on it, so it must
    not take Qwen's findings for the reviewer the project chose."""
    client = _Client(
        {"run_id": "r1", "state": "RUNNING", "unavailable_reason": ""},
        [_completed(answered_by={"qwen3-coder-plus": 1})],
    )
    _wire(monkeypatch, client)

    out = await _review(client)

    assert f"reviewed by: {_REVIEWER}" in out
    assert (
        "  answered by: qwen3-coder-plus (1 unit) — not the model the project chose" in out
    )


@pytest.mark.asyncio
async def test_the_chosen_model_answering_adds_nothing(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """The control: a line the agent would read every time says nothing it can act on."""
    client = _Client({"run_id": "r1", "state": "RUNNING", "unavailable_reason": ""})
    _wire(monkeypatch, client)

    out = await _review(client)

    assert "answered by" not in out


@pytest.mark.asyncio
async def test_a_run_that_names_no_reviewer_is_not_given_one(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """An older review-service leaves the field empty; printing a default there would
    name a reviewer nobody recorded."""
    client = _Client(
        {"run_id": "r1", "state": "RUNNING", "unavailable_reason": ""},
        [_completed(reviewer_model="")],
    )
    _wire(monkeypatch, client)

    out = await _review(client)

    assert "reviewed by" not in out


@pytest.mark.asyncio
async def test_a_run_that_could_not_start_is_never_polled(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """An empty id read back answers UNKNOWN, turning "never started" into "lost".

    That is the one confusion that costs a second review, so the tool must not make
    the call at all — asserting the WORDING alone would pass on an implementation
    that polls first and then ignores the answer.
    """
    client = _Client(
        {
            "run_id": "",
            "state": "FAILED",
            "unavailable_reason": "review-service unreachable",
        },
    )
    _wire(monkeypatch, client)

    out = await _review(client)

    assert client.polls == []
    assert "DID NOT START" in out
    assert "review-service unreachable" in out


@pytest.mark.asyncio
async def test_still_running_at_the_ceiling_is_not_clean_and_re_attaches(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """The expensive misreading: no findings yet, rendered as nothing found.

    The instruction has to be actionable, and it only is because the dispatch id is
    derived from the CONTENT of the change — so an identical call re-attaches to this
    run instead of paying for a second review.
    """
    client = _Client({"run_id": "r1", "state": "RUNNING"}, [_running()])
    _wire(monkeypatch, client)

    out = await _review(client)

    assert "STILL RUNNING" in out
    assert "r1" in out
    assert "again" in out
    assert "Nothing was raised" not in out
    assert len(client.polls) >= 2, "the ceiling was reached without a single retry"


@pytest.mark.asyncio
async def test_a_failed_run_carries_its_cause_and_is_not_the_never_started_sentence(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """One is ours before anything was spent, the other happened mid-run."""
    broke = _Client(
        {"run_id": "r1", "state": "RUNNING"},
        [{"state": "FAILED", "run_id": "r1", "failure_reason": "the model refused"}],
    )
    _wire(monkeypatch, broke)
    failed = await _review(broke)

    never = _Client(
        {"run_id": "", "state": "FAILED", "unavailable_reason": "no worker"},
    )
    _wire(monkeypatch, never)
    did_not_start = await _review(never)

    assert "the model refused" in failed
    assert "DID NOT START" not in failed
    assert failed != did_not_start


@pytest.mark.asyncio
async def test_unknown_is_neither_never_started_nor_clean(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """Read as "never started" it costs a second review; read as clean it costs trust."""
    client = _Client(
        {"run_id": "r1", "state": "RUNNING"}, [{"state": "UNKNOWN", "run_id": "r1"}],
    )
    _wire(monkeypatch, client)

    out = await _review(client)

    assert "r1" in out
    assert "Nothing was raised" not in out
    assert "DID NOT START" not in out
    assert "STILL RUNNING" not in out


@pytest.mark.asyncio
async def test_a_state_nobody_filled_is_reported_rather_than_read_as_clean(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """`UNSPECIFIED` cannot be minted by review-service, so reaching it is a finding."""
    client = _Client(
        {"run_id": "r1", "state": "RUNNING"},
        [{"state": "UNSPECIFIED", "run_id": "r1"}],
    )
    _wire(monkeypatch, client)

    out = await _review(client)

    assert "UNSPECIFIED" in out
    assert "Nothing was raised" not in out


@pytest.mark.asyncio
async def test_a_completed_run_carrying_no_result_is_not_clean(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """An empty findings list is the strongest claim this surface makes.

    It must be unreachable from a read that carries nothing to have found them in.
    """
    client = _Client(
        {"run_id": "r1", "state": "RUNNING"},
        [{"state": "COMPLETED", "run_id": "r1", "result": None}],
    )
    _wire(monkeypatch, client)

    out = await _review(client)

    assert "Nothing was raised" not in out
    assert "r1" in out


@pytest.mark.asyncio
async def test_the_ceiling_is_derived_from_the_budget_of_the_files_dispatched(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """The file count is a legal argument, and it is the only one this caller holds.

    `review_poll_ceiling_seconds` blesses an upper bound in its own docstring: a group is
    one or more files of one directory, so groups never outnumber files. The patch
    carries exactly one file, so the budget must be asked about exactly one.
    """
    client = _Client({"run_id": "r1", "state": "RUNNING"}, [_completed()])
    _wire(monkeypatch, client)

    await _review(client)

    assert budget_calls == [1]


@pytest.mark.asyncio
async def test_the_poll_asks_for_the_id_the_dispatch_minted(
    monkeypatch: pytest.MonkeyPatch, budget_calls: list[int],
) -> None:
    """An id built here rather than read off the handle polls a run nobody started."""
    client = _Client({"run_id": "run-9f3c", "state": "RUNNING"}, [_running("run-9f3c")])
    _wire(monkeypatch, client)

    await _review(client)

    assert client.polls
    assert set(client.polls) == {("pid", "run-9f3c")}


class _Reader:
    """A `_collect_run` double: a scripted read sequence, last entry repeating."""

    def __init__(self, reads: list[dict[str, Any]]) -> None:
        self._reads = reads
        self.calls: list[tuple[str, str]] = []

    async def get_review_run(self, project_id: str, run_id: str) -> dict[str, Any]:
        self.calls.append((project_id, run_id))
        return self._reads[min(len(self.calls) - 1, len(self._reads) - 1)]


@pytest.mark.asyncio
async def test_the_first_read_happens_with_no_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run already finished when the dispatch returned must not cost a sleep.

    Asserted against `asyncio.sleep` itself rather than against wall-clock time: a
    two-second wait is invisible to a test that only checks the answer.
    """
    slept: list[float] = []

    async def _record(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _record)
    reader = _Reader([_completed()])

    read = await local_review._collect_run(reader, "pid", "r1", ceiling_seconds=600.0)

    assert read["state"] == "COMPLETED"
    assert reader.calls == [("pid", "r1")]
    assert slept == []


@pytest.mark.asyncio
async def test_the_deadline_is_checked_after_the_read_not_before() -> None:
    """A ceiling of zero must still buy one read.

    A loop testing its deadline first returns without ever asking, so a run that
    finished during the dispatch would be reported as "still running" — an answer the
    service had already contradicted.
    """
    reader = _Reader([_completed()])

    read = await local_review._collect_run(reader, "pid", "r1", ceiling_seconds=0.0)

    assert reader.calls == [("pid", "r1")]
    assert read["state"] == "COMPLETED"


@pytest.mark.asyncio
async def test_the_poll_stops_at_the_first_state_that_is_not_running() -> None:
    reader = _Reader([_running(), _completed(), {"state": "FAILED", "run_id": "r1"}])

    read = await local_review._collect_run(reader, "pid", "r1", ceiling_seconds=5.0)

    assert len(reader.calls) == 2
    assert read["state"] == "COMPLETED"


@pytest.mark.asyncio
async def test_the_poll_returns_the_last_read_and_never_invents_a_failure() -> None:
    """`RUNNING` back from here means the ceiling was reached, not that anything broke.

    A helper that answered FAILED at its own deadline would put a second verdict beside
    review-service's, and the two would disagree on exactly the runs that matter.
    """
    reader = _Reader([_running()])

    read = await local_review._collect_run(
        reader, "pid", "r1", ceiling_seconds=_TINY_CEILING,
    )

    assert read["state"] == "RUNNING"
    assert len(reader.calls) >= 2


@pytest.mark.asyncio
async def test_every_wait_is_clamped_to_what_is_left_of_the_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unclamped wait turns a bounded ceiling into an unbounded one.

    The first wait is 2 s against a 50 ms ceiling, so an implementation that sleeps
    `wait` rather than `min(wait, remaining)` overshoots by 40x on the very first pass.
    """
    slept: list[float] = []
    real_sleep = asyncio.sleep

    async def _record(delay: float) -> None:
        slept.append(delay)
        await real_sleep(delay)

    monkeypatch.setattr(asyncio, "sleep", _record)
    reader = _Reader([_running()])

    await local_review._collect_run(
        reader, "pid", "r1", ceiling_seconds=_TINY_CEILING,
    )

    assert slept, "the loop never waited, so nothing was clamped"
    assert max(slept) <= _TINY_CEILING
