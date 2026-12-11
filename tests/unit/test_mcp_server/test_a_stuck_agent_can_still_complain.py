"""`report_impediment` must survive the two things that would silence it.

The tool is the ACTIVE half of the impediments page — the only channel through which
the REASON for a workaround reaches a human. Both of its failure modes are silent, and
both leave the page looking healthy, because the passive half (`refused_tools`, what
the runner observed) keeps producing rows either way:

1. **A profile hides it.** `Write` is what the tool does, and `Write` is excluded by
   `minimal` and `review` — the most restricted postures, which is exactly where an
   agent is most likely to be blocked. A complaint channel that disappears under the
   profiles that CAUSE complaints reports "no problems" forever. `Meta` is the marker
   that cannot be filtered, and this gate is what keeps it one.

2. **A precondition raises before the report is sent.** The tool resolves a project
   first, and `resolve_project` raises when nothing matches. The single report worth
   the most — an agent that cannot see its own project — is the one that exception
   would delete.

Both are derived rather than restated: the profile half iterates every profile the
config declares, so a profile added later is covered without anyone remembering.

## What these gates do NOT prove

They prove the tool is REGISTERED and that no profile can HIDE it. They say nothing
about whether it can be REACHED. Those come apart, and did so on this tree the day
this was written: after a restart of `mcp-server`, every already-connected session
held a session id the server no longer knew, and the entire MCP surface answered
`HTTP 404` for hours. Present in the allowed set, unreachable in fact — and the
complaint channel rides the same transport as the failure, so it could not report
it.

Read a green run here as "no profile hides the complaint channel", never as "an
agent that gets stuck can complain". The second claim needs a live call, and the
only thing that still records an impediment when the transport itself is down is
the PASSIVE half — the runner writing `refused_tools` into a database the agent
never touches.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_shared.tools.profiles import ToolMarker, load_profiles

from tests.unit.test_mcp_server.mcp_roster import full_roster

_TOOL = "report_impediment"


def test_the_server_can_register_it() -> None:
    """Read from the real registry, not from the import that would filter it."""
    assert _TOOL in full_roster().names, (
        f"{_TOOL} is not registered; the ACTIVE half of the impediments page has no "
        "producer, and the page's emptiness would mean nothing"
    )


def test_it_asks_for_all_three_sentences() -> None:
    """An operator needs the cause, the workaround and the fix, or the row is inert.

    Derived from the tool's own signature: a rename that drops one of them fails here
    rather than showing up as a column of blanks on the page months later.
    """
    parameters = set(full_roster().parameters[_TOOL])

    assert {"could_not", "worked_around", "would_unblock"} <= parameters, (
        f"{_TOOL} declares {sorted(parameters)}; without all three the report says "
        "that something went wrong and nothing an operator can act on"
    )


def test_no_profile_can_hide_the_complaint_channel() -> None:
    """Every profile the config declares, including any added after this was written."""
    registry = load_profiles()

    assert _TOOL in registry.tool_markers, (
        f"{_TOOL} carries no markers in mcp_tool_profiles.yml; an unclassified tool "
        "is kept by every profile today, which is the right answer for the wrong "
        "reason and stops being true the moment somebody classifies it"
    )

    hidden = sorted(
        name
        for name in registry.profiles
        if _TOOL not in registry.resolve_tools_for_profile(name)
    )

    assert not hidden, (
        f"{_TOOL} is excluded by profiles {hidden}. An agent under one of those "
        "cannot report a wall it hit, and its silence is indistinguishable from a "
        "run with no walls in it"
    )


def test_the_marker_that_makes_that_true_is_meta_rather_than_luck() -> None:
    """Names the mechanism, so a future edit reads as a decision rather than a typo.

    Without this, swapping `Meta` for `Write` and simultaneously widening `minimal`
    would keep the test above green while re-opening the hole for the next profile.
    """
    markers = load_profiles().tool_markers[_TOOL]

    assert ToolMarker.Meta in markers, (
        f"{_TOOL} is reachable today by the accident of its markers rather than by "
        "Meta, which is the only marker profile resolution cannot filter"
    )


@pytest.mark.asyncio
async def test_a_report_survives_a_project_that_will_not_resolve() -> None:
    """The complaint is sent with an empty project rather than being lost.

    This is the input where the broken version answers wrongly: with the try/except
    removed, `resolve_project` raising deletes the report entirely, and every other
    assertion in this file still passes.
    """
    from mcp_server.tools.impediments import report_impediment

    client = MagicMock()
    client.report_agent_impediment = AsyncMock(return_value={"id": "rep-9"})

    with patch(
        "mcp_server.tools.impediments.resolve_project",
        new=AsyncMock(side_effect=ValueError("No project specified.")),
    ), patch("mcp_server.tools.impediments.get_client", return_value=client):
        answer = await report_impediment(
            could_not="work out which project I am in",
            worked_around="guessed from the repository directory name",
            would_unblock="a project id on the job",
        )

    client.report_agent_impediment.assert_awaited_once()
    assert client.report_agent_impediment.await_args.kwargs["project_id"] == ""
    assert (
        client.report_agent_impediment.await_args.kwargs["could_not"]
        == "work out which project I am in"
    )
    assert "rep-9" in answer


@pytest.mark.asyncio
async def test_a_resolved_project_still_travels() -> None:
    """The control for the test above: tolerance must not become indifference."""
    from mcp_server.tools.impediments import report_impediment

    client = MagicMock()
    client.report_agent_impediment = AsyncMock(return_value={"id": "rep-10"})

    with patch(
        "mcp_server.tools.impediments.resolve_project",
        new=AsyncMock(return_value="proj-1"),
    ), patch("mcp_server.tools.impediments.get_client", return_value=client):
        await report_impediment(could_not="write knowledge on this branch")

    assert client.report_agent_impediment.await_args.kwargs["project_id"] == "proj-1"
