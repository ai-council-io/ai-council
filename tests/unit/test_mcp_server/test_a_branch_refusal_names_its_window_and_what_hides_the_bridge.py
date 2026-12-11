"""A "Branch unknown" refusal says how long the wait is, and what actually hides the session bridge.

Production, 2026-09-22. A user with two checkouts of K3CRM (`PROJ-10454`, `PROJ-10722`) was refused on
44 % of their knowledge writes for a month. The refusal said two things, and neither could be acted
on:

* "wait for its reading to age out of the window" — with no window and no age. The window is the
  gateway's memo TTL (12 h), and a reading refreshes on every hook call in its checkout, so
  "wait" is sometimes minutes and sometimes never. Now each reading is printed with its age and the
  time it leaves the window, from the gateway's own `lookup.window_seconds`.
* "Re-run install-hooks.sh, which registers the bridge" — the user did, and nothing changed. The
  bridge WAS registered; a `.mcp.json` defining `ai-council` in a directory above the session
  (installers before 2026-06-30 wrote one wherever they were run) overrode it, and
  `claude mcp get ai-council` kept reporting the bridge. Measured on Claude Code 2.1.280 with a
  control: the same session connects through the bridge once that file is gone. Now the refusal
  names that file as the cause to look for.

Every gateway answer here is produced by the REAL route (`get_session_branch`) over the real memo,
with only Redis replaced: the refusal is read against what the gateway emits, not against a
payload written by the same hand as the text.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

import pytest
from api_gateway import branch_memo
from api_gateway.reader_at import ReaderAt
from api_gateway.routes import conventions
from mcp_server.tools.branch_anchors import resolve_anchors
from mcp_server.tools.branch_placement import _branch_refusal

from tests.unit.branch_memo_double import FakeRedis, use_fake_redis
from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

PID = "11111111-1111-1111-1111-111111111111"
NOW = 1_790_000_000
_HAS_BRANCHES = {"branches": [{"name": "develop", "repo_id": "r-1", "status": "active"}]}


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    return use_fake_redis(monkeypatch)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The memo's clock, settable: a reading is written at NOW - age and read at NOW."""
    now = [NOW]
    monkeypatch.setattr(branch_memo.time, "time", lambda: now[0])
    return now


async def _gateway_answer(clock: list[int], readings: dict[str, int]) -> dict[str, Any]:
    """What the gateway says to a client that names neither session nor tree (no bridge)."""
    for i, (branch, age) in enumerate(readings.items()):
        clock[0] = NOW - age
        await branch_memo.remember(
            f"s-{i}", PID, ReaderAt(branch=branch), f"TREE_{i}", user_id="u", session_tree=f"TREE_{i}",
        )
    clock[0] = NOW
    caller = SimpleNamespace(state=SimpleNamespace(treeless=False, user_id="u"))
    return await conventions.get_session_branch(caller, PID)  # type: ignore[arg-type]


async def _refusal(answer: dict[str, Any], **caller: str) -> str:
    client = gateway_double(get_session_branch=answer, list_branches=_HAS_BRANCHES)
    with calling_as(**caller):
        resolution = await resolve_anchors(client, PID)
    refusal = _branch_refusal(resolution)
    assert refusal is not None, "control: two readings and no tree must refuse"
    return refusal


def _line_of(text: str, branch: str) -> str:
    """The line that dates this branch's reading — not the sentence listing both branches."""
    lines = [line for line in text.splitlines() if branch in line and "leaves the window" in line]
    assert lines, f"no line says when {branch}'s reading leaves the window:\n{text}"
    return lines[0]


@pytest.mark.asyncio
async def test_each_reading_is_named_with_the_time_it_leaves_the_window(
    redis: FakeRedis, clock: list[int],
) -> None:
    answer = await _gateway_answer(clock, {"PROJ-10454": 30_000, "PROJ-10722": 1_257})

    refusal = await _refusal(answer)

    assert "PROJ-10454, PROJ-10722" in refusal, "control: this is the two-readings ambiguity"
    assert "12 h" in refusal, "the window itself is named"
    assert "leaves the window in 3 h 40 min" in _line_of(refusal, "PROJ-10454")
    assert "leaves the window in 11 h 39 min" in _line_of(refusal, "PROJ-10722")
    assert "in 3 h 40 min, when PROJ-10454" in refusal, (
        "the soonest the write can succeed without anyone acting: when all but one reading have left"
    )
    lookup = re.search(r"<lookup [^>]*>", refusal)
    assert lookup is not None and 'window_seconds="43200"' in lookup.group(0)
    assert re.search(r'<reading branch="PROJ-10722"[^>]*leaves_window_in_seconds="41943"', refusal)


@pytest.mark.asyncio
async def test_without_a_bridge_the_refusal_names_the_file_that_hides_it(
    redis: FakeRedis, clock: list[int],
) -> None:
    answer = await _gateway_answer(clock, {"PROJ-10454": 30_000, "PROJ-10722": 1_257})

    refusal = await _refusal(answer)

    assert ".mcp.json" in refusal, "the measured cause: a project-scoped entry overrides the bridge"
    assert "above" in refusal, "the file is looked for in every directory ABOVE the session too"
    assert "claude mcp get" in refusal, (
        "the one check a user reaches for reports the bridge while the file overrides it"
    )
    assert "install-hooks.sh" in refusal
    assert "new session" in refusal.lower(), "a running client keeps the servers it started with"


@pytest.mark.asyncio
async def test_a_client_whose_bridge_runs_is_not_sent_looking_for_the_file(
    redis: FakeRedis, clock: list[int],
) -> None:
    """Control: a bridge that named the session is running, so no `.mcp.json` overrides it."""
    answer = await _gateway_answer(clock, {"PROJ-10454": 30_000, "PROJ-10722": 1_257})

    refusal = await _refusal(answer, session_id="s-live", source="hook")

    assert "PROJ-10454, PROJ-10722" in refusal, "control: still the ambiguity"
    assert ".mcp.json" not in refusal
    assert "leaves the window in 11 h 39 min" in _line_of(refusal, "PROJ-10722"), (
        "the window is about the readings, not about the bridge, so it is named here too"
    )


@pytest.mark.asyncio
async def test_a_gateway_that_does_not_name_its_window_gets_no_guessed_one(
    redis: FakeRedis, clock: list[int],
) -> None:
    """Deployments are not atomic. An older gateway reports no window, and restating 12 h here
    would print a number from memory the day the memo's TTL moves."""
    answer = await _gateway_answer(clock, {"PROJ-10454": 30_000, "PROJ-10722": 1_257})
    del answer["lookup"]["window_seconds"]

    refusal = await _refusal(answer)

    assert "PROJ-10454, PROJ-10722" in refusal, "control: still the ambiguity"
    assert "leaves the window" not in refusal
    assert "12 h" not in refusal
    assert "leaves_window_in_seconds" not in refusal


@pytest.mark.asyncio
async def test_with_three_checkouts_the_refusal_ends_when_all_but_one_have_left(
    redis: FakeRedis, clock: list[int],
) -> None:
    """Two readings cannot tell "the first to leave" from "all but the last to leave"; three can.

    The write is answered once ONE reading remains, so the refusal ends when the second-longest-
    lived reading leaves — and the longest-lived one is where the entry would then land.
    """
    answer = await _gateway_answer(
        clock, {"feat/soon": 39_600, "feat/middle": 25_200, "feat/late": 3_600},
    )

    refusal = await _refusal(answer)

    assert "feat/late, feat/middle, feat/soon" in refusal, "control: a three-way ambiguity"
    assert "ends in 5 h, when feat/middle" in refusal, (
        "one reading leaving is not enough while two remain"
    )
    assert "lands on feat/late" in refusal
