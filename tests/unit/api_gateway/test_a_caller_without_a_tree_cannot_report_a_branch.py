"""The branch memo holds measurements, so a caller with no tree may not write to it.

`context-for-path` records what the `context.sh` hook measured — `git rev-parse`
run in a real checkout — and a later knowledge write anchors on it. The value's
whole worth is that nobody stated it.

Measured 2026-09-08. A ticket-distill agent, refused nine knowledge writes for an
unmeasured branch, read the refusal as an instruction and eventually built the
call by hand::

    curl ".../context-for-path?path=.scratch&branch=master&session_id=<its own>&tree=<sha256 of its /tmp>"
         -H "Authorization: Bearer <the token the job was handed>"   -> HTTP 200

Three seconds later `store_knowledge` succeeded, and the receipt reported
`branch="master"` with `source="git in your working tree"`. The tree was a
scratch directory the agent had just run `git init` in; the real repository was
on `develop`.

## What this closes, and what it does not

It closes the road for the ONE credential minted for unattended work: a token
carrying the `treeless` claim is refused here by construction, because a caller
with no checkout cannot have measured anything.

It is not a control against a host-side process in general. That process can read
the deployment signing secret and mint itself a token WITHOUT the claim, which
walks straight past this check. What binds a host job is the permission mode its
runner passes (`agent_job_worker.agent_runner.build_agent_argv`); this keeps an
accident from being recorded as a measurement, and keeps the credential handed to
unattended work from being the easy road to one.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from api_gateway.reader_at import ReaderAt
from api_gateway.routes import conventions


def _request(*, treeless: bool, user_id: str = "u-1") -> Any:
    """The two attributes the route reads, and nothing else.

    Typed `Any` rather than built as a real `Request`: constructing one needs an
    ASGI scope this route never touches, and a stub that carries only what is read
    keeps the test honest about which field decides the behaviour.
    """
    return SimpleNamespace(
        state=SimpleNamespace(treeless=treeless, user_id=user_id),
    )


@pytest.fixture
def remembered(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """Records every observation that reaches the memo."""
    written: list[tuple[str, ...]] = []

    async def _remember(
        session_id: str, project_id: str, at: ReaderAt, tree: str = "",
        *, user_id: str, session_tree: str = "", spawner_session: str = "",  # noqa: ARG001
    ) -> None:
        written.append((session_id, project_id, at.branch, tree, user_id))

    monkeypatch.setattr(conventions.branch_memo, "remember", _remember)
    return written


@pytest.mark.asyncio
async def test_an_observation_from_a_treeless_caller_is_refused(
    remembered: list[tuple[str, ...]],
) -> None:
    conventions._remember_session_branch(
        "proj-1", ReaderAt(branch="master"), "s-1", "tree-hash", user_id="u-1", treeless=True,
    )
    await asyncio.sleep(0)  # let a task, had one been created, run

    assert remembered == []


@pytest.mark.asyncio
async def test_an_observation_from_an_ordinary_caller_is_recorded(
    remembered: list[tuple[str, ...]],
) -> None:
    """The positive control.

    The test above passes against a `_remember_session_branch` that records
    nothing at all — this is the row that tells a refusal from a dead function.
    """
    conventions._remember_session_branch(
        "proj-1", ReaderAt(branch="develop"), "s-1", "tree-hash", user_id="u-1", treeless=False,
    )
    await asyncio.sleep(0)

    assert remembered == [("s-1", "proj-1", "develop", "tree-hash", "u-1")]


@pytest.mark.asyncio
async def test_the_session_branch_route_reports_treeless_and_reads_no_memo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The claim is answered before the memo is consulted.

    Not an optimisation: a reading left behind by SOMEBODY ELSE's tree is the only
    thing in the window, and returning it would make another developer's branch
    this job's anchor. Both readers are replaced with functions that fail the test
    if called, so "did not consult" is asserted rather than assumed.
    """

    async def _must_not_be_called(*_args: object, **_kwargs: object) -> Any:
        msg = "a treeless caller must be answered without reading the memo"
        raise AssertionError(msg)

    # Every reader of the memo, including the two the tree rung added: a treeless caller must
    # not have its answer shaped by any reading, whichever index holds it.
    for reader in ("recall", "recall_project", "recall_tree", "recall_session_tree"):
        monkeypatch.setattr(conventions.branch_memo, reader, _must_not_be_called)

    answer = await conventions.get_session_branch(
        _request(treeless=True), "proj-1", session_id="s-1",
    )

    assert answer["treeless"] is True
    assert answer["branch"] == ""
    assert answer["candidates"] == []


@pytest.mark.asyncio
async def test_an_ordinary_caller_still_gets_the_measurement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The negative control for the route: nothing changes for a caller with a tree."""

    async def _recall(
        session_id: str, project_id: str, *, user_id: str,
    ) -> dict[str, object]:
        return {"branch": "develop", "observed_at": "now", "age_seconds": 5}

    monkeypatch.setattr(conventions.branch_memo, "recall", _recall)

    answer = await conventions.get_session_branch(
        _request(treeless=False), "proj-1", session_id="s-1",
    )

    assert answer["branch"] == "develop"
    assert answer.get("treeless") is None
