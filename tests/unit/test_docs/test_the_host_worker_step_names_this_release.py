"""The host agent-job worker's update step exists, and names the version this release speaks.

## What compose cannot reach

`ai-council-agent-jobs` is served by a worker installed on the HOST, outside the stack
(`docs/agent-job-worker-deploy.md`). Neither `deploy-stack.sh` nor `docker compose up -d --build`
touches it, so a deploy that moves the contract leaves it behind — and every job on that queue is
then refused by `require_contract` with a non-retryable error. Loudly, which is the good half; but
only once somebody tries, which is the bad half (audit AF-257).

## Why this is a test and not a line in a checklist

The remedy is two sentences of prose, and prose is exactly the thing "Correctness must not depend
on a hand-maintained registry" forbids relying on: the person who bumps the version is the person
who forgets to document it. So the expectation is DERIVED from
:data:`~ai_council_shared.agent_job_contract.AGENT_JOB_CONTRACT_VERSION` — the next bump fails
here until the operator-facing text catches up.

## What it deliberately does NOT check

That the text is correct, or useful, or that anyone reads it. A gate on a document can only reach
presence. What it does reach is the one failure that has actually happened to this project twice:
a version moving while the sentence describing its consequence stayed behind.
"""

from __future__ import annotations

import pathlib
import re

from ai_council_shared.agent_job_contract import AGENT_JOB_CONTRACT_VERSION

ROOT = pathlib.Path(__file__).resolve().parents[3]
DEPLOY_DOC = ROOT / "docs" / "agent-job-worker-deploy.md"
DEPLOY_SH = ROOT / "scripts" / "deploy-stack.sh"

#: Where the constant lives. Named so the release script can be checked for READING it.
CONTRACT_MODULE = "agent_job_contract.py"


def test_the_contract_version_is_a_number_worth_checking() -> None:
    """Without this, a version that failed to import as an int would make the rest vacuous."""
    assert isinstance(AGENT_JOB_CONTRACT_VERSION, int)
    assert AGENT_JOB_CONTRACT_VERSION >= 1


def test_the_deploy_doc_has_a_row_for_this_version() -> None:
    """Every version an operator can be running needs a line saying what it costs them.

    Matched as a table row rather than as a bare number: `2` appears in prose, in port
    numbers and in unrelated counts, so a substring search would pass on a document that says
    nothing about the version at all.
    """
    text = DEPLOY_DOC.read_text(encoding="utf-8")
    rows = re.findall(r"^\|\s*(\d+)\s*\|", text, re.M)
    assert rows, (
        f"{DEPLOY_DOC.name} has no version table at all — the host worker's update step is "
        "where `WORKER_UPDATE_HINT` sends an operator, and it must say which versions exist"
    )
    assert str(AGENT_JOB_CONTRACT_VERSION) in rows, (
        f"the queue speaks contract v{AGENT_JOB_CONTRACT_VERSION} and "
        f"{DEPLOY_DOC.name} documents only {sorted(rows)}. A bump means a worker built against "
        "the older version can no longer do its job correctly — say what the operator must do "
        "about it, in the table, beside the versions that came before."
    )


def _printed_lines(script: pathlib.Path) -> str:
    """Only what the script PRINTS through `log`, never the whole file.

    Reading the whole file once passed a mutation that stripped the operator-facing
    line while leaving the same words in a comment three lines above it: the gate was
    then checking that the AUTHOR knew about the worker, not that the operator is told.
    """
    printed = "\n".join(re.findall(r'^\s*log "(.*)"\s*$', script.read_text(encoding="utf-8"), re.M))
    assert printed, f"{script.name} prints nothing through `log` — this gate reads the wrong shape"
    return printed


def test_the_deploy_road_names_the_host_worker_too() -> None:
    """`deploy-stack.sh` is the only road that leaves the worker behind AND says nothing.

    Enumerated over every deploy road in the tree rather than assumed, 2026-08-26:

    ===================  ==========================  ==========================
    road                 moves the host worker?      tells the operator?
    ===================  ==========================  ==========================
    the release build    no — it builds images       yes (audit AF-257)
    deploy-stack.sh      no — compose only           THIS TEST
    kit/install.sh       YES: systemctl stop, then   does not need to
                         reinstall, then enable
    ===================  ==========================  ==========================

    The bundle installer owns `HOST_UNITS` and restarts them itself, so the worker moves
    with that road by construction. The release build does not move it and says so. The
    deploy road — the one this project's own instructions make the ONLY way to deploy an
    existing install — did neither, so the notice reached exactly the audience that was
    already building from source and not the one running a deploy (audit AF-344).

    This is the third instance of one shape in this repository: a mechanism serving one
    channel out of two (the Qdrant store migration, 2026-08-16; SonarQube provisioning,
    2026-07-24). Both were repaired the same way — by making the mechanism serve both
    roads — and so is this.
    """
    printed = _printed_lines(DEPLOY_SH)
    assert "agent-job worker" in printed, (
        "deploy-stack.sh says nothing about the host agent-job worker. It is the one part "
        "of a deploy compose does not reach, and this script is the road the project's own "
        "instructions name for deploying an existing install"
    )
    text = DEPLOY_SH.read_text(encoding="utf-8")
    assert CONTRACT_MODULE in text, (
        f"deploy-stack.sh must READ the version out of {CONTRACT_MODULE} rather than restate "
        "it — a number typed into a shell script is one bump away from telling the operator a lie"
    )
    hard_coded = re.findall(r"agent-job contract v(\d+)", printed)
    assert not hard_coded, (
        f"deploy-stack.sh spells the contract version literally as {hard_coded}; it must "
        "interpolate the value it read from the contract module"
    )
