"""The branch road measures ``fork..head``, where the fork is found by the clone that holds it.

Production, 2026-09-25: `ReviewChangeWorkflow` measured ``overlay_base..head`` — the tip of
acme-develop against the branch — and a 24-file merge request came back as 270 files, 246 of
them other people's work reversed (``knowledge/note/051d7b472a7d44108d09078435d2c47b``). The
fork point is a question only the review clone can answer (git, depth, the credential to dig
deeper), so the PROLOGUE asks it and the measurement diffs from the answer (ADR-169).

What these tests hold:

* the prologue is asked for the fork with both ends, and the measurement is taken FROM it;
* the answer says what it is true of — ``base_sha`` is the fork, ``base_line_sha`` the tip it
  was measured against, ``merged_at`` the merge that took the branch in;
* a fork that cannot be named is a MEASUREMENT with the reason, and nothing is measured;
* an input written before this change measures exactly as it did (ADR-047: the old road's
  arguments and commands are untouched, so a history recorded by it replays).
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.git_branches.fork_point import ForkPoint
from ai_council_shared.review_material import MaterialClone
from ai_council_shared.workflows.review_change import (
    ReviewChangeInput,
    ReviewChangeMeasurement,
)
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from orchestrator_service.activities.review_material import resolve_review_bases
from orchestrator_service.workflows.review_change import ReviewChangeWorkflow
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-review-change-fork"

_BASES: dict[str, Any] = {}
_BASES_ARGS: list[list[Any]] = []
_MEASURE_ARGS: list[tuple[str, str]] = []


@activity.defn(name="resolve_review_identity")
async def mock_resolve_review_identity(project_id: str, repo_id: str) -> dict[str, str]:
    return {
        "remote": "https://forge.example/acme/web.git", "remote_reason": "",
        "owner_id": "owner-1", "owner_role": "admin", "company_id": "co-1",
        "provider": "gitlab", "provider_repo_id": "42", "unknown_reason": "",
    }


@activity.defn(name="resolve_review_bases")
async def mock_resolve_review_bases(
    project_id: str,
    repo_id: str,
    remote: str,
    wanted: list[str],
    owner_id: str = "",
    provider: str = "",
    provider_repo_id: str = "",
    fork_of: list[str] | None = None,
) -> dict[str, Any]:
    _BASES_ARGS.append([
        project_id, repo_id, remote, wanted, owner_id, provider, provider_repo_id, fork_of,
    ])
    return dict(_BASES)


@activity.defn(name="measure_review_change")
async def mock_measure_review_change(
    project_id: str, repo_id: str, base: str, head: str,
) -> ReviewChangeMeasurement:
    _MEASURE_ARGS.append((base, head))
    return ReviewChangeMeasurement(
        files=[ChangedFile(path="task/one.py", operation="added", blob_sha="s1")],
        base_sha=base, head_sha=head,
    )


@pytest.fixture(autouse=True)
def _reset() -> None:
    _BASES_ARGS.clear()
    _MEASURE_ARGS.clear()
    _BASES.clear()
    _BASES.update({
        "resolvable": ["tip-sha", "head-sha"],
        "unresolved_reason": "", "unreadable_reason": "", "credential_reason": "",
        "deepened": True,
        "fork_sha": "fork-sha", "merged_at": "merge-sha", "fork_reason": "",
    })


_ADDRESS = ReviewMaterialAddress(
    project_id="pid", repo_id="rid", base_sha="tip-sha", head_sha="head-sha",
)


async def _run(inp: ReviewChangeInput, *, case: str) -> ReviewChangeMeasurement:
    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE, workflows=[ReviewChangeWorkflow],
            activities=[
                mock_resolve_review_identity, mock_resolve_review_bases,
                mock_measure_review_change,
            ],
        )
        task = asyncio.create_task(_serve(worker))
        try:
            return await env.client.execute_workflow(
                ReviewChangeWorkflow.run, inp,
                id=f"test-review-change-fork-{case}", task_queue=QUEUE,
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class TestTheForkRoad:
    @pytest.mark.asyncio
    async def test_the_prologue_is_asked_for_the_fork_and_the_change_is_measured_from_it(
        self,
    ) -> None:
        out = await _run(ReviewChangeInput(address=_ADDRESS, measure_from_fork=True), case="a")

        assert _BASES_ARGS[0][7] == ["tip-sha", "head-sha"]
        assert _MEASURE_ARGS == [("fork-sha", "head-sha")]
        assert out.reason == ""
        assert (out.base_sha, out.head_sha) == ("fork-sha", "head-sha")
        assert out.base_line_sha == "tip-sha"
        assert out.merged_at == "merge-sha"

    @pytest.mark.asyncio
    async def test_a_fork_that_cannot_be_named_is_an_answer_and_nothing_is_measured(
        self,
    ) -> None:
        _BASES.update({"fork_sha": "", "merged_at": "", "fork_reason": (
            "head-sha was fast-forwarded into its base, and git keeps no record of where "
            "such a branch began"
        )})
        out = await _run(ReviewChangeInput(address=_ADDRESS, measure_from_fork=True), case="b")

        assert _MEASURE_ARGS == []
        assert out.files == []
        assert "fast-forwarded" in out.reason
        assert "Nothing was reviewed" in out.reason
        assert (out.base_sha, out.head_sha) == ("tip-sha", "head-sha")

    @pytest.mark.asyncio
    async def test_a_prologue_that_answers_no_fork_at_all_is_refused_by_name(self) -> None:
        # An orchestrator activity older than the fork question answers without the keys.
        for key in ("fork_sha", "merged_at", "fork_reason"):
            _BASES.pop(key)
        out = await _run(ReviewChangeInput(address=_ADDRESS, measure_from_fork=True), case="c")

        assert _MEASURE_ARGS == []
        assert "left its base" in out.reason
        assert "Nothing was reviewed" in out.reason


class TestTheRoadBeforeTheFork:
    @pytest.mark.asyncio
    async def test_an_input_without_the_question_measures_exactly_as_before(self) -> None:
        out = await _run(ReviewChangeInput(address=_ADDRESS), case="d")

        assert len(_BASES_ARGS[0]) == 8 and _BASES_ARGS[0][7] is None
        assert _MEASURE_ARGS == [("tip-sha", "head-sha")]
        assert (out.base_sha, out.head_sha) == ("tip-sha", "head-sha")
        assert out.base_line_sha == ""


class TestTheActivityAsksTheClone:
    @pytest.mark.asyncio
    async def test_the_fork_question_reaches_the_clone_and_its_answer_comes_back(
        self,
    ) -> None:
        seen: dict[str, Any] = {}

        async def fake_ensure(*_: Any, **kwargs: Any) -> MaterialClone:
            seen.update(kwargs)
            return MaterialClone(
                resolvable=frozenset(kwargs["wanted"]),
                fork=ForkPoint(sha="fork-sha", merged_at="merge-sha"),
            )

        with patch(
            "orchestrator_service.activities.review_material.ensure_material", fake_ensure,
        ):
            out = await resolve_review_bases(
                "p", "r", "/projects/web", ["tip-sha", "head-sha"],
                fork_of=["tip-sha", "head-sha"],
            )
        assert seen["fork_of"] == ("tip-sha", "head-sha")
        assert (out["fork_sha"], out["merged_at"], out["fork_reason"]) == (
            "fork-sha", "merge-sha", "",
        )

    @pytest.mark.asyncio
    async def test_a_fork_the_clone_could_not_name_carries_its_reason(self) -> None:
        async def fake_ensure(*_: Any, **kwargs: Any) -> MaterialClone:
            return MaterialClone(
                resolvable=frozenset(kwargs["wanted"]),
                fork=ForkPoint(reason="too shallow", needs_history=True),
            )

        with patch(
            "orchestrator_service.activities.review_material.ensure_material", fake_ensure,
        ):
            out = await resolve_review_bases(
                "p", "r", "/projects/web", ["tip-sha", "head-sha"],
                fork_of=["tip-sha", "head-sha"],
            )
        assert out["fork_sha"] == ""
        assert out["fork_reason"] == "too shallow"

    @pytest.mark.asyncio
    async def test_without_the_question_the_answer_carries_no_fork_keys(self) -> None:
        async def fake_ensure(*_: Any, **kwargs: Any) -> MaterialClone:
            assert kwargs.get("fork_of") is None
            return MaterialClone(resolvable=frozenset(kwargs["wanted"]))

        with patch(
            "orchestrator_service.activities.review_material.ensure_material", fake_ensure,
        ):
            out = await resolve_review_bases("p", "r", "/projects/web", ["tip-sha"])
        assert "fork_sha" not in out
