"""Reading a review's material where git lives — the branch road's second ask.

`ReviewHunksWorkflow` answers the question `ReviewChangeWorkflow` deliberately
does not: what changed INSIDE these files. It is asked once, after the model has
replied, for the files of the groups that actually produced findings — which is
why the first ask can carry only paths and the whole diff never crosses a hop.

## What is tested here rather than through the sibling

The prologue is shared, and `test_the_sighted_reviewer_is_equipped_or_refuses_by_name`
already drives its eight causes. Sharing the code does not share the outcome:
this road could still flatten every one of them into "the material could not be
read" on the way out, with every test over there still green. So a refusal is
swept again through THIS workflow's return value.

Three properties belong to this road alone:

* **an empty ask is answered before the prologue.** It is the healthy case — no
  group found anything — and the two failures it guards against point opposite
  ways: standing a clone up to read nothing spends a fetch on the best outcome,
  and reaching git with an empty pathspec reads the WHOLE diff, because git
  treats ``--`` with nothing after it as no limit at all;
* **the files reach the activity whole**, both ends of a rename included, since
  ``-M`` cannot recognise a rename it is only allowed to see one side of;
* **a refusal is a measurement carrying a reason, never an exception** — the
  caller awaits this workflow FOR the answer, and a raise would arrive as
  Temporal's own "Workflow task failed" with the cause one unwrap away.
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
from ai_council_shared.git_branches.diff_text import ChangedFile, DiffHunk
from ai_council_shared.workflows.review_change import (
    ReviewHunksInput,
    ReviewHunksMeasurement,
)
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from orchestrator_service.workflows.review_hunks import ReviewHunksWorkflow
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-review-hunks"

_IDENTITY: dict[str, Any] = {}
_BASES: dict[str, Any] = {}
_READ: list[ReviewHunksMeasurement] = []
_IDENTITY_RAISES: list[str] = []
_READ_RAISES: list[str] = []

#: Activity names in call order. An empty ask must pay for nothing before it,
#: and a read must not mint a credential it has no knowledge base to open.
_CALLED: list[str] = []
#: Everything `measure_review_hunks` was handed.
_READ_ARGS: list[dict[str, Any]] = []

#: A rename, which is the shape that proves the file crossed WHOLE: git needs
#: both ends to recognise one, and a hop that dropped `previous_path` would show
#: the reviewer a whole file as new work.
_RENAMED = ChangedFile(
    operation="modified", path="pkg/new_name.py",
    previous_path="pkg/old_name.py", blob_sha="s1", mode="100644",
)


@activity.defn(name="resolve_review_identity")
async def mock_resolve_review_identity(
    project_id: str, repo_id: str,
) -> dict[str, str]:
    _CALLED.append("resolve_review_identity")
    if _IDENTITY_RAISES:
        raise RuntimeError(_IDENTITY_RAISES[0])
    return dict(_IDENTITY)


@activity.defn(name="resolve_review_bases")
async def mock_resolve_review_bases(
    project_id: str,
    repo_id: str,
    remote: str,
    wanted: list[str],
    owner_id: str = "",
    provider: str = "",
    provider_repo_id: str = "",
) -> dict[str, Any]:
    _CALLED.append("resolve_review_bases")
    return dict(_BASES)


@activity.defn(name="mint_ingest_token")
async def mock_mint_ingest_token(
    owner_id: str, owner_role: str, company_id: str,
) -> str:
    _CALLED.append("mint_ingest_token")
    return "a-minted-token"


@activity.defn(name="measure_review_hunks")
async def mock_measure_review_hunks(
    project_id: str, repo_id: str, base: str, head: str,
    files: list[ChangedFile],
) -> ReviewHunksMeasurement:
    _CALLED.append("measure_review_hunks")
    _READ_ARGS.append({
        "project_id": project_id, "repo_id": repo_id,
        "base": base, "head": head, "files": list(files),
    })
    if _READ_RAISES:
        raise RuntimeError(_READ_RAISES[0])
    return _READ[0]


@pytest.fixture(autouse=True)
def _reset() -> None:
    """The healthy world, restored between cases."""
    _CALLED.clear()
    _READ_ARGS.clear()
    _IDENTITY_RAISES.clear()
    _READ_RAISES.clear()
    _IDENTITY.clear()
    _IDENTITY.update({
        "remote": "https://forge.example/acme/web.git",
        "remote_reason": "",
        "owner_id": "owner-1",
        "owner_role": "admin",
        "company_id": "co-1",
        "provider": "gitlab",
        "provider_repo_id": "42",
        "unknown_reason": "",
    })
    _BASES.clear()
    _BASES.update({
        "resolvable": ["base-sha", "head-sha"],
        "unresolved_reason": "",
        "unreadable_reason": "",
        "credential_reason": "",
        "deepened": False,
    })
    _READ.clear()
    _READ.append(ReviewHunksMeasurement(hunks=[
        DiffHunk(
            file_path="pkg/new_name.py", new_start=12,
            lines=("-old", "+new", " kept"),
        ),
    ]))


def _address(**overrides: str) -> ReviewMaterialAddress:
    fields: dict[str, str] = {
        "project_id": "pid",
        "repo_id": "rid",
        "base_sha": "base-sha",
        "head_sha": "head-sha",
    }
    fields.update(overrides)
    return ReviewMaterialAddress(**fields)


async def _run(
    address: ReviewMaterialAddress,
    files: list[ChangedFile] | None = None,
    *,
    case: str = "case",
) -> ReviewHunksMeasurement:
    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[ReviewHunksWorkflow],
            activities=[
                mock_resolve_review_identity,
                mock_resolve_review_bases,
                mock_mint_ingest_token,
                mock_measure_review_hunks,
            ],
        )
        task = asyncio.create_task(_serve(worker))
        try:
            return await env.client.execute_workflow(
                ReviewHunksWorkflow.run,
                ReviewHunksInput(
                    address=address,
                    files=[_RENAMED] if files is None else files,
                ),
                id=f"test-review-hunks-{case}",
                task_queue=QUEUE,
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


# --- the read path ------------------------------------------------------------


@pytest.mark.asyncio
async def test_it_answers_with_the_material_of_the_files_it_was_given() -> None:
    out = await _run(_address())

    assert out.reason == ""
    assert [h.file_path for h in out.hunks] == ["pkg/new_name.py"]
    assert out.hunks[0].new_start == 12
    assert out.hunks[0].lines == ("-old", "+new", " kept")


@pytest.mark.asyncio
async def test_a_file_reaches_git_with_both_ends_of_its_rename() -> None:
    """The half a hop is most likely to drop, and the cost of dropping it.

    ``-M`` recognises a rename by comparing the two sides. Arrive with only the
    new path and git has nothing to match against, so it reports the file as a
    fresh addition — every line prefixed ``+`` — and the reviewer raises findings
    against lines nobody touched, each of which anchors cleanly because the lines
    really are in the new file.
    """
    await _run(_address(project_id="p9", repo_id="r9"))

    assert _READ_ARGS == [{
        "project_id": "p9", "repo_id": "r9",
        "base": "base-sha", "head": "head-sha",
        "files": [_RENAMED],
    }]
    assert _READ_ARGS[0]["files"][0].previous_path == "pkg/old_name.py"


@pytest.mark.asyncio
async def test_the_material_is_read_only_after_the_clone_is_stood_up() -> None:
    """Minutes pass between the two asks while a model thinks.

    A read that assumed the first ask's clone survived would fail with git's own
    confusion — a commit "not found" in a repository that has it — instead of the
    prologue's named cause.
    """
    await _run(_address())

    assert _CALLED.index("resolve_review_bases") < _CALLED.index(
        "measure_review_hunks",
    )


@pytest.mark.asyncio
async def test_reading_material_mints_no_credential_it_has_no_use_for() -> None:
    """The same deliberate difference the sibling measurement makes.

    Reading hunks opens a diff in a checkout; it touches no knowledge base, so a
    token minted for it would be a credential written into a workflow history —
    plain JSON, no payload codec — that nothing in the run reads.
    """
    await _run(_address())

    assert "mint_ingest_token" not in _CALLED


# --- the empty ask ------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_empty_ask_reads_nothing_and_stands_nothing_up() -> None:
    """The healthy outcome: every group came back without a finding.

    Both failures this guards against are silent. Standing the clone up would
    spend a fetch on the best case; reaching git with an empty pathspec would
    read the ENTIRE diff, because ``--`` with nothing after it is not a limit.
    """
    out = await _run(_address(), files=[], case="empty")

    assert out.hunks == []
    assert out.reason == "", (
        "asking about nothing is a question with the answer 'nothing', not a "
        "failed read — a reason here would be reported as material that could "
        "not be obtained"
    )
    assert _CALLED == [], (
        f"an empty ask paid for {_CALLED}; it must answer before the prologue"
    )


# --- refusals -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_addressless_read_names_its_own_cause() -> None:
    """Reachable from a default-constructed input — what a garbled payload is."""
    out = await _run(ReviewMaterialAddress(), case="addressless")

    assert out.hunks == []
    assert "named no project" in out.reason
    assert _CALLED == []


@pytest.mark.asyncio
async def test_a_prologue_refusal_arrives_verbatim() -> None:
    """Passed through, not re-composed.

    The prologue wraps the cause in its own sentence naming who repairs it, so
    what this road must not do is wrap it AGAIN. A second wrapper would either
    bury the actionable half or replace it with this workflow's generic wording,
    and the reader would be sent to check the orchestrator over a project setting.
    """
    _IDENTITY["remote"] = ""
    _IDENTITY["remote_reason"] = (
        "this project has no repository URL configured. Next step: set it in "
        "the project's settings"
    )

    out = await _run(_address(), case="no-remote")

    assert out.hunks == []
    assert _IDENTITY["remote_reason"] in out.reason, (
        "the cause was reworded or clipped on the way out; whoever reads it is "
        "then told to repair somebody else's problem"
    )
    assert not any(
        mine in out.reason
        for mine in ("could not read the material", "named no project")
    ), (
        f"this workflow added its own wrapper to a sentence the prologue had "
        f"already finished: {out.reason!r}"
    )


@pytest.mark.asyncio
async def test_an_activity_that_cannot_answer_becomes_a_reason() -> None:
    """The activity answers a git failure with DATA, so reaching here means it
    could not answer at all — it crashed, or outlived its attempts. Still a
    measurement: the caller wants a reason against the files it asked about, not
    a transport status one unwrap deep.
    """
    _READ_RAISES.append("boom")

    out = await _run(_address(), case="activity-dead")

    assert out.hunks == []
    assert "could not read the material" in out.reason
    assert "no finding could be placed" in out.reason


@pytest.mark.asyncio
async def test_no_refusal_is_ever_raised() -> None:
    """A control over every refusal above, asserted as one property.

    Each case is checked individually, but nothing above would notice if a NEW
    refusal were added that raised instead — and a raise reaches the caller as
    Temporal's "Workflow task failed", which names the transport where the cause
    belongs.
    """
    cases = [
        (ReviewMaterialAddress(), None, "sweep-addressless"),
        (_address(), [], "sweep-empty"),
        (_address(), None, "sweep-healthy"),
    ]
    for address, files, case in cases:
        out = await _run(address, files, case=case)
        assert isinstance(out, ReviewHunksMeasurement)
