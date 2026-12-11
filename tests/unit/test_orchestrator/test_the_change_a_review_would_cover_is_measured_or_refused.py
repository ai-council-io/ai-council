"""Measuring a review's change where git lives — and refusing by name.

`ReviewChangeWorkflow` is the orchestrator half of 5.M.2.a: review-service holds
no git and no `/clones`, so it sends an ADDRESS and gets back the files that
differ between its two ends. Everything hard about it is the same thing
`ReviewGroupsWorkflow` does — stand the material up, or refuse with a sentence
naming who repairs it — which is why both roads call one `stand_up_material`.

## What these tests are for, given that the prologue is already gated

`test_the_sighted_reviewer_is_equipped_or_refuses_by_name` drives those eight
causes through the OTHER workflow. Sharing the code does not share the outcome:
this road could still collapse all eight into "the change could not be measured"
on the way out, and every test over there would stay green. So the causes are
swept again HERE, through this workflow's own return value.

Three properties are this road's alone:

* a refusal is a MEASUREMENT carrying a reason, never an exception — the caller
  awaits this workflow for an answer, and a raise would arrive as Temporal's
  own "Workflow task failed" with the cause one unwrap away;
* the reviewed ends come back with the answer, so the file list is signed by
  what it is true of rather than by the caller's memory of what it asked;
* nothing on the return leg carries diff text. That is the entire reason the
  measurement moved to this side, and it is asserted against the TYPE rather
  than against a fixture, because a fixture that carries no hunks proves only
  that this test did not write any.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from typing import Any, get_args, get_origin

import pytest
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.workflows.review_change import (
    ReviewChangeInput,
    ReviewChangeMeasurement,
)
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from orchestrator_service.workflows.review_change import ReviewChangeWorkflow
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-review-change"

#: What each mocked activity answers, replaced per test.
_IDENTITY: dict[str, Any] = {}
_BASES: dict[str, Any] = {}
_MEASURED: list[ReviewChangeMeasurement] = []
#: Raised by the activity of the same name when set.
_IDENTITY_RAISES: list[str] = []
_BASES_RAISES: list[str] = []
_MEASURE_RAISES: list[str] = []

#: Activity names in call order — a refusal must not pay for work after it, and
#: a measurement must not mint a credential it has no graph to open.
_CALLED: list[str] = []
#: Everything `measure_review_change` was handed.
_MEASURE_ARGS: list[dict[str, str]] = []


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
    if _BASES_RAISES:
        raise RuntimeError(_BASES_RAISES[0])
    return dict(_BASES)


@activity.defn(name="mint_ingest_token")
async def mock_mint_ingest_token(
    owner_id: str, owner_role: str, company_id: str,
) -> str:
    _CALLED.append("mint_ingest_token")
    return "a-minted-token"


@activity.defn(name="measure_review_change")
async def mock_measure_review_change(
    project_id: str, repo_id: str, base: str, head: str,
) -> ReviewChangeMeasurement:
    _CALLED.append("measure_review_change")
    _MEASURE_ARGS.append({
        "project_id": project_id, "repo_id": repo_id, "base": base, "head": head,
    })
    if _MEASURE_RAISES:
        raise RuntimeError(_MEASURE_RAISES[0])
    return _MEASURED[0]


def _reset_state() -> None:
    """The healthy world, restored between cases."""
    _CALLED.clear()
    _MEASURE_ARGS.clear()
    _IDENTITY_RAISES.clear()
    _BASES_RAISES.clear()
    _MEASURE_RAISES.clear()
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
    _MEASURED.clear()
    _MEASURED.append(ReviewChangeMeasurement(
        files=[
            ChangedFile(path="a/one.py", operation="modified", blob_sha="s1"),
            ChangedFile(path="b/two.py", operation="added", blob_sha="s2"),
        ],
        base_sha="base-sha",
        head_sha="head-sha",
    ))


@pytest.fixture(autouse=True)
def _reset() -> None:
    _reset_state()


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
    address: ReviewMaterialAddress, *, case: str = "case",
) -> ReviewChangeMeasurement:
    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[ReviewChangeWorkflow],
            activities=[
                mock_resolve_review_identity,
                mock_resolve_review_bases,
                mock_mint_ingest_token,
                mock_measure_review_change,
            ],
        )
        task = asyncio.create_task(_serve(worker))
        try:
            return await env.client.execute_workflow(
                ReviewChangeWorkflow.run,
                ReviewChangeInput(address=address),
                id=f"test-review-change-{case}",
                task_queue=QUEUE,
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


# --- the measured path --------------------------------------------------------


@pytest.mark.asyncio
async def test_it_answers_with_the_files_and_the_ends_they_are_true_of() -> None:
    out = await _run(_address())

    assert out.reason == ""
    assert [f.path for f in out.files] == ["a/one.py", "b/two.py"]
    assert [f.blob_sha for f in out.files] == ["s1", "s2"]
    assert (out.base_sha, out.head_sha) == ("base-sha", "head-sha")


@pytest.mark.asyncio
async def test_the_measurement_is_taken_in_the_clone_the_prologue_stood_up() -> None:
    """The address reaches git whole, and only AFTER the material exists.

    An activity that measured before the clone was fetched would read whatever
    happened to be on disk — most often a tree from an earlier run, which
    answers plausibly and about the wrong commits.
    """
    await _run(_address(project_id="p9", repo_id="r9"))

    assert _MEASURE_ARGS == [{
        "project_id": "p9", "repo_id": "r9",
        "base": "base-sha", "head": "head-sha",
    }]
    assert _CALLED.index("resolve_review_bases") < _CALLED.index(
        "measure_review_change",
    )


@pytest.mark.asyncio
async def test_a_measurement_mints_no_credential_it_has_no_use_for() -> None:
    """A deliberate difference from the sighted review, not an omission.

    Measuring opens a diff in a checkout and answers with paths; it reads no
    knowledge base, so a token minted for it would be a credential written into
    a workflow history — plain JSON, no payload codec — that nothing in the run
    needs. Asserted because the natural way to share the prologue is to share
    ALL of it.
    """
    await _run(_address())

    assert "mint_ingest_token" not in _CALLED


@pytest.mark.asyncio
async def test_two_ends_that_differ_by_nothing_is_an_answer_not_a_failure() -> None:
    """The control that gives `reason` its meaning.

    Without it, "no files" and "nothing was read" would be one state, and a
    caller would report an unread range as a clean review of an empty change.
    """
    _MEASURED.clear()
    _MEASURED.append(ReviewChangeMeasurement(
        base_sha="base-sha", head_sha="head-sha",
    ))

    out = await _run(_address(), case="empty")

    assert out.files == []
    assert out.reason == ""


# --- refusals -----------------------------------------------------------------


def _refusals() -> dict[str, ReviewMaterialAddress]:
    """Each cause's name, and the address that reaches it.

    The world is broken by the setter that goes with the name; the address is
    only what the caller asked for.
    """
    return {
        "no address at all": ReviewMaterialAddress(),
        "one end only": _address(base_sha=""),
        "state-service unreadable": _address(),
        "settled unknown": _address(),
        "no remote": _address(),
        "no owner": _address(),
        "material failed": _address(),
        "git could not read the clone": _address(),
        "an end is not in the clone": _address(),
        "the measurement itself failed": _address(),
    }


def _break_world(cause: str) -> None:
    if cause == "state-service unreadable":
        _IDENTITY_RAISES.append("connection refused")
    elif cause == "settled unknown":
        _IDENTITY["unknown_reason"] = "this project no longer exists"
    elif cause == "no remote":
        _IDENTITY["remote"] = ""
        _IDENTITY["remote_reason"] = "the repository has no clone URL"
    elif cause == "no owner":
        _IDENTITY["owner_id"] = ""
    elif cause == "material failed":
        _BASES_RAISES.append("the clone could not be fetched: disk full")
    elif cause == "git could not read the clone":
        _BASES["unreadable_reason"] = "fatal: could not read Username"
    elif cause == "an end is not in the clone":
        _BASES["unresolved_reason"] = "head-sha is not in the first 500 commits"
    elif cause == "the measurement itself failed":
        _MEASURE_RAISES.append("the activity crashed")


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", list(_refusals()))
async def test_a_refusal_is_an_answer_carrying_a_reason_never_an_exception(
    cause: str,
) -> None:
    """The caller awaits this workflow FOR the answer.

    A raise reaches it as Temporal's own "Workflow task failed" with the real
    sentence one unwrap away — and whatever reports the run would then name the
    transport where the cause belongs.
    """
    _break_world(cause)

    out = await _run(_refusals()[cause], case=cause.replace(" ", "-"))

    assert out.reason, f"{cause!r} produced no reason"
    assert out.files == []
    assert "measure_review_change" not in _CALLED or cause == (
        "the measurement itself failed"
    )


@pytest.mark.asyncio
async def test_a_refusal_still_says_which_ends_were_asked_for() -> None:
    """What the caller records the failure against.

    A refusal with empty ends is indistinguishable from a refusal about a
    different line, and the run that stores it has nothing to key the retry on.
    """
    _IDENTITY["owner_id"] = ""

    out = await _run(_address(base_sha="b7", head_sha="h7"), case="ends")

    assert out.reason
    assert (out.base_sha, out.head_sha) == ("b7", "h7")


@pytest.mark.asyncio
async def test_no_two_causes_share_a_sentence() -> None:
    """The property the whole refusal design rests on, re-checked on THIS road.

    Sharing `stand_up_material` does not share this: a workflow that caught
    every refusal and returned one house sentence would pass every test above
    and every test of the other road. Different people repair these — an
    ownerless project, a deployment with no clone URL, a sha that is not in the
    tree — and a reader sent to the wrong one loses the time the sentence was
    written to save.
    """
    seen: dict[str, str] = {}
    for cause, address in _refusals().items():
        _reset_state()
        _break_world(cause)
        out = await _run(address, case=f"distinct-{cause.replace(' ', '-')}")
        assert out.reason, f"{cause!r} produced no reason"
        seen[cause] = out.reason

    collisions = {
        (a, b)
        for a, ra in seen.items()
        for b, rb in seen.items()
        if a < b and ra == rb
    }
    assert not collisions, (
        f"these causes are reported with the same sentence: {sorted(collisions)}. "
        f"The reader repairs them in different places."
    )


# --- the return leg -----------------------------------------------------------


def _reachable_fields(cls: type, seen: set[type]) -> list[tuple[type, str, object]]:
    """Every dataclass field the answer can carry, following nested types."""
    if cls in seen or not dataclasses.is_dataclass(cls):
        return []
    seen.add(cls)
    found: list[tuple[type, str, object]] = []
    for f in dataclasses.fields(cls):
        found.append((cls, f.name, f.type))
        for arg in (f.type, *get_args(f.type)):
            if isinstance(arg, type):
                found.extend(_reachable_fields(arg, seen))
    return found


def test_the_answer_carries_no_field_a_hunk_could_travel_in() -> None:
    """The one property the whole hop exists for, asserted on the TYPE.

    A change of five hundred files is roughly a megabyte and a half of diff
    against about thirty kilobytes of paths. Measuring here rather than in
    review-service moves that material OFF the wire — and a field added to the
    answer later would put it straight back on the return leg, where the same
    payload ceiling applies and nothing else in this file would notice: every
    test above passes on a fixture that simply carries no hunks.
    """
    banned = ("hunk", "diff", "patch", "body", "content", "text")
    offending = [
        f"{owner.__name__}.{name}"
        for owner, name, _ in _reachable_fields(ReviewChangeMeasurement, set())
        if any(word in name.lower() for word in banned)
    ]
    assert not offending, (
        f"{offending} can carry diff text back to review-service, which is the "
        f"hop this workflow was written to take it off. If a field genuinely "
        f"must cross, measure the payload ceiling first — the probe is in the "
        f"module docstring of ai_council_shared.workflows.review_change."
    )


def test_the_files_it_answers_with_are_the_producer_s_own_type() -> None:
    """No mapper between `changed_files` and its reader.

    A review-shaped copy of `ChangedFile` would need one, and a field added to
    one side of a mapper nobody remembers is dropped in silence.
    """
    files = next(
        f for f in dataclasses.fields(ReviewChangeMeasurement) if f.name == "files"
    )
    annotation = files.type
    if isinstance(annotation, str):  # `from __future__ import annotations`
        assert annotation == "list[ChangedFile]", annotation
        return
    assert get_origin(annotation) is list
    assert get_args(annotation) == (ChangedFile,)
