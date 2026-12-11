"""A branch refusal says how the branch was looked for, and picks its advice by what was found.

Before 2026-09-17 the refusal chose between three texts by two booleans, and on production it gave
the wrong one for the case that mattered: a session in a worktree, renamed by telemetry to
`<id>-resumed-N`, was told "Two different branches were reported by YOUR OWN checkouts … finish or
close its work" — advice about closing a checkout, for a lookup that had simply asked about a
session id no hook ever used. Nothing in the message could show the reader that.

Now the gateway reports each rung it asked (`lookup`), and the refusal prints those facts in a
`<lookup>` block and chooses the advice from them:

    the caller's tree is known and has not reported  -> READ a file of THIS checkout; the other
                                                        checkouts' readings are named as NOT used
    no tree known, two readings                      -> the ambiguity, plus WHY no tree was known:
                                                        no session bridge, or one too old to name it
    nothing at all                                   -> as before

Driven through `resolve_anchors` with the request headers a session bridge sets and the answer the
gateway gives, so the facts reach the text through the real road.
"""

from __future__ import annotations

import re

import pytest
from mcp_server.tools.branch_anchors import resolve_anchors
from mcp_server.tools.branch_placement import _branch_refusal

from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

PID = "11111111-1111-1111-1111-111111111111"
_HAS_BRANCHES = {"branches": [{"name": "stable", "repo_id": "r-1", "status": "active"}]}


def _tree_not_reported() -> dict[str, object]:
    return {
        "branch": "", "observed_at": None, "age_seconds": None, "source": "", "candidates": [],
        "lookup": {
            "session": "miss", "tree": "miss", "tree_source": "client", "project": "not_asked",
            "readings": [{"branch": "stable", "observed_at": 1, "age_seconds": 340}],
        },
    }


def _two_readings_no_tree() -> dict[str, object]:
    return {
        "branch": "", "observed_at": None, "age_seconds": None, "source": "project",
        "candidates": ["feat/a", "stable"],
        "lookup": {
            "session": "not_sent", "tree": "not_sent", "tree_source": "", "project": "several",
            "readings": [
                {"branch": "feat/a", "observed_at": 2, "age_seconds": 60},
                {"branch": "stable", "observed_at": 1, "age_seconds": 340},
            ],
        },
    }


def _reads(text: str) -> bool:
    return bool(re.search(r"\bREAD(ING)?\b", text))


@pytest.mark.asyncio
async def test_a_known_tree_that_has_not_reported_is_told_to_read_in_that_tree() -> None:
    client = gateway_double(get_session_branch=_tree_not_reported(), list_branches=_HAS_BRANCHES)

    with calling_as(session_id="s-1", source="hook", tree="0123456789abcdef"):
        resolution = await resolve_anchors(client, PID)
    refusal = _branch_refusal(resolution)

    assert refusal is not None
    assert "not reported a branch" in refusal
    assert _reads(refusal), "the remedy is a read in this checkout"
    assert "stable" in refusal and "not used" in refusal, (
        "the reading from the other checkout is named, and named as deliberately unused"
    )
    assert "Two different branches" not in refusal, (
        "control: this is not an ambiguity, and the ambiguity's advice (close a checkout) "
        "would send the reader to the wrong remedy"
    )
    lookup = re.search(r"<lookup [^>]*>", refusal)
    assert lookup is not None, "the facts travel with the refusal"
    assert 'tree="miss"' in lookup.group(0)
    assert 'tree_from="client"' in lookup.group(0)
    assert 'session="miss"' in lookup.group(0)


@pytest.mark.asyncio
async def test_an_ambiguity_without_a_bridge_says_the_bridge_is_what_would_resolve_it() -> None:
    client = gateway_double(get_session_branch=_two_readings_no_tree(), list_branches=_HAS_BRANCHES)

    with calling_as():
        resolution = await resolve_anchors(client, PID)
    refusal = _branch_refusal(resolution)

    assert refusal is not None
    assert "feat/a, stable" in refusal
    assert "install-hooks.sh" in refusal, (
        "with no session bridge the client names neither its session nor its tree, and that "
        "is the cause the reader can remove"
    )
    assert not _reads(refusal), "reading more files does not resolve two readings"


@pytest.mark.asyncio
async def test_an_ambiguity_with_a_bridge_that_named_no_tree_says_the_bridge_is_old() -> None:
    """A bridge is running (it named the session) but sent no tree: it predates the tree header."""
    payload = _two_readings_no_tree()
    payload["lookup"] = {**payload["lookup"], "session": "miss"}  # type: ignore[dict-item]
    client = gateway_double(get_session_branch=payload, list_branches=_HAS_BRANCHES)

    with calling_as(session_id="s-1", source="hook"):
        resolution = await resolve_anchors(client, PID)
    refusal = _branch_refusal(resolution)

    assert refusal is not None
    assert "older" in refusal and "install-hooks.sh" in refusal
    assert "without the session bridge" not in refusal, (
        "control: the two causes are told apart — this client HAS a bridge"
    )


@pytest.mark.asyncio
async def test_an_ambiguity_for_a_session_its_spawner_named_says_to_read_in_the_checkout() -> None:
    """AI Chat and the host jobs name their RUN and no tree. Neither has a session bridge, so the
    bridge advice is a remedy nobody there can apply; a read, though, reports under that very
    session (`AI_COUNCIL_SPAWNER_SESSION_ID`), and the next write finds it."""
    payload = _two_readings_no_tree()
    payload["lookup"] = {**payload["lookup"], "session": "miss"}  # type: ignore[dict-item]
    client = gateway_double(get_session_branch=payload, list_branches=_HAS_BRANCHES)

    with calling_as(session_id="ws-1", source="spawner"):
        resolution = await resolve_anchors(client, PID)
    refusal = _branch_refusal(resolution)

    assert refusal is not None
    assert "feat/a, stable" in refusal, "control: this is still the ambiguity"
    assert "install-hooks.sh" not in refusal
    assert _reads(refusal)
    lookup = re.search(r"<lookup [^>]*>", refusal)
    assert lookup is not None and 'session_source="spawner"' in lookup.group(0)


@pytest.mark.asyncio
async def test_a_gateway_that_reports_no_lookup_still_refuses_with_the_old_diagnosis() -> None:
    """Deployments are not atomic: an older gateway answers without `lookup`."""
    client = gateway_double(
        get_session_branch={"branch": "", "candidates": []}, list_branches=_HAS_BRANCHES,
    )

    with calling_as(session_id="s-1", source="hook", tree="0123456789abcdef"):
        resolution = await resolve_anchors(client, PID)
    refusal = _branch_refusal(resolution)

    assert refusal is not None
    assert "Nothing has been measured yet" in refusal
    assert _reads(refusal)
