"""A refusal may state the versions it compared; it may not name a cause it cannot see.

2026-09-02, live stand. `run_branch_overlay_analysis` was refused with

    this worker's **image** predates the current release … rebuild and recreate:
    docker compose up -d --build analysis-worker

and the image was not the problem. That container mounts `packages/shared/src` from the tree,
so its file already read `ANALYSIS_CONTRACT_VERSION = 2` while the process refused v2 — it had
started 33 hours before the edit. A restart was the whole fix; the message sent the operator to
rebuild an image from an uncommitted working tree instead.

## Why the fix is not simply "say restart"

The same stand carried BOTH shapes at once, which is what makes the diagnosis unavailable
rather than merely wrong:

    analysis-worker   created with docker-compose.override.yml   -> sources mounted, restart fixes it
    temporal          created without it                         -> runs what was baked, restart cannot

Which world a container is in is answered by its labels, and this process cannot read them. So
the honest message leads with the remedy correct in both worlds and names the CONDITION under
which the cheaper one applies — the ordering is the load-bearing part, because an operator sent
to restart a container with no mount watches the failure return and stops believing the text.

## What is asserted here, and what deliberately is not

The wording is not pinned — a test that pins prose fails on every edit and teaches people to
update it without reading. What is pinned is the pair of properties the incident turned on:
the message must NOT assert the unmeasurable cause, and it MUST carry both remedies with the
cheap one conditional. Plus the versions, which are the thing actually measured.
"""

from __future__ import annotations

import re

import pytest
from ai_council_shared.analysis_contract import (
    ANALYSIS_CONTRACT_VERSION,
    ANALYSIS_WORKER_QUEUE,
    WORKER_UPDATE_HINT,
)
from analysis_worker.contract import require_contract
from temporalio.exceptions import ApplicationError


def _refusal() -> ApplicationError:
    with pytest.raises(ApplicationError) as caught:
        require_contract(ANALYSIS_CONTRACT_VERSION + 1, activity="run_branch_overlay_analysis")
    return caught.value


def test_a_contract_this_build_can_honour_is_not_refused() -> None:
    """The control, and it runs first: without it every assertion below passes on a
    guard that refuses everything, including work it could have done."""
    require_contract(ANALYSIS_CONTRACT_VERSION, activity="run_full_analysis")
    require_contract(ANALYSIS_CONTRACT_VERSION - 1, activity="run_full_analysis")


def test_the_refusal_carries_both_versions_and_the_activity() -> None:
    """These three are what the process actually measured."""
    message = str(_refusal())

    assert f"v{ANALYSIS_CONTRACT_VERSION}" in message
    assert f"v{ANALYSIS_CONTRACT_VERSION + 1}" in message
    assert "run_branch_overlay_analysis" in message
    assert ANALYSIS_WORKER_QUEUE in message, (
        "the queue is missing — a reader with several workers cannot tell which one refused"
    )


def test_the_refusal_does_not_blame_the_image() -> None:
    """The exact sentence that was wrong, and the reason it was wrong.

    On a mounted stand the image is current and the process is not, so naming the image
    is a claim about something this code cannot observe.
    """
    message = str(_refusal())

    assert not re.search(r"\bimage\s+predates\b", message), (
        "the refusal is again asserting that the IMAGE is old. This process cannot see "
        "whether its container mounts the source tree, and on a mounted stand the image "
        "is already current while only the process is stale — measured 2026-09-02, where "
        "this sentence sent an operator to rebuild from an uncommitted tree"
    )


def test_the_refusal_says_when_this_process_read_its_contract() -> None:
    """The fact that replaces the diagnosis: a reader can place the failure in time.

    Anything built or edited after this instant has not reached the refusing process,
    which is exactly the comparison that identified the defect in the first place.
    """
    message = str(_refusal())

    assert re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", message), (
        "no load timestamp in the refusal — the reader is left comparing their edit "
        "against nothing, which is how 'the image is old' became a guess"
    )


def test_the_remedy_valid_in_both_worlds_leads_and_the_cheap_one_is_conditional() -> None:
    """Ordering is the property, not politeness.

    A restart offered first, unconditioned, is wrong for every container created without
    the override — and its failure mode is silent repetition of the same error, which is
    what teaches an operator to stop reading these messages.
    """
    hint = WORKER_UPDATE_HINT

    assert "--build" in hint, "the remedy that works in both worlds is gone"
    assert "restart" in hint, (
        "the cheaper remedy is gone — a mounted stand is then told to rebuild an image "
        "that was never the problem, which is the opposite error"
    )
    assert hint.index("--build") < hint.index("restart"), (
        "the conditional remedy leads. An operator whose container has no source mount "
        "restarts, sees the identical failure, and learns the message is unreliable"
    )
    assert "docker-compose.override.yml" in hint and "docker inspect" in hint, (
        "the restart is offered without the condition that makes it correct, or without "
        "the command that answers it — the reader cannot tell which world they are in, "
        "and this process cannot tell them"
    )
