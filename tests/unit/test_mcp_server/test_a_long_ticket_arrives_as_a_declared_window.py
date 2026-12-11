"""`get_ticket` on a busy ticket sends a window it DECLARES, not a page it silently truncates.

## What it used to do instead

Everything. Every journal of the ticket, in source order, with no bound anywhere: prod ticket
#10542 rendered 66 957 characters — roughly three times the whole response budget the other
tools hold themselves to. The client's own cap then decides what the agent sees, and a cap
that fires at the transport does not leave a note.

The size gate could not see it either: `test_a_size_argument_meets_a_bound.py` derives its
population from tools that take an `int` size argument, and `get_ticket` took none — the tool
whose answer had no bound was, by construction, the one the bound-checker skipped.

## The three properties

* **The description is FIRST and WHOLE.** It is what the ticket is; the journals are what
  happened to it. A window that can push the description out has traded the answer for its
  history.
* **The history is windowed from the NEWEST end.** A ticket accumulates journals for years,
  and the ones that matter to somebody reading it today are the last ones. Windowing from the
  start would deliver the oldest and stop.
* **The notice comes BEFORE the journals it describes.** The same lesson the knowledge body
  window records: a "there is more" line at the END is exactly the line a truncating client
  cuts, so a statement about a loss sits where the loss has not happened yet.
"""

from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.tools.response_budget import estimate_tokens
from mcp_server.tools.tickets import get_ticket

PID = "11111111-1111-1111-1111-111111111111"


def _ticket(journals: int, *, note_chars: int = 900) -> dict[str, Any]:
    return {
        "external_id": "10542",
        "subject": "A ticket somebody has been arguing about for two years",
        "status": "Проверка заказчиком",
        "description": "DESCRIPTION-MARKER " + ("описание " * 40),
        "journals": [
            {
                "author": f"user-{i}",
                "created_on": f"2026-01-{(i % 28) + 1:02d}T10:00:00Z",
                "notes": f"J{i}-MARKER " + ("подробности обсуждения " * (note_chars // 22)),
            }
            for i in range(journals)
        ],
        "attachments": [{"filename": "спека.pdf", "filesize": "10", "content_url": "u"}],
    }


async def _call(ticket: dict[str, Any], **kw: Any) -> str:
    with patch(
        "mcp_server.tools.tickets.resolve_project", AsyncMock(return_value=PID),
    ), patch("mcp_server.tools.tickets.get_client") as client:
        client.return_value.get_ticket = AsyncMock(return_value=ticket)
        return await get_ticket("10542", **kw)


def _shown(out: str) -> list[int]:
    """Which journals the answer actually carries, by their marker."""
    return [int(m) for m in re.findall(r"J(\d+)-MARKER", out)]


@pytest.mark.asyncio
class TestABusyTicket:
    async def test_the_answer_stays_inside_the_response_budget(self) -> None:
        out = await _call(_ticket(120))

        # The bound the other tools hold themselves to. Without it the client's transport cap
        # decides, and it decides silently.
        assert estimate_tokens(out) <= 20_000, (
            f"{len(out)} characters ≈ {estimate_tokens(out)} tokens — over the response budget"
        )

    async def test_the_description_survives_whole(self) -> None:
        """A window that can push the description out has traded the answer for its history."""
        out = await _call(_ticket(120))

        assert "DESCRIPTION-MARKER" in out
        assert out.index("DESCRIPTION-MARKER") < out.index("<journals")

    async def test_the_newest_journals_are_the_ones_that_arrive(self) -> None:
        out = await _call(_ticket(120))
        shown = _shown(out)

        assert shown, "no journal arrived at all"
        assert shown[0] == 119, f"the window starts at J{shown[0]}, not at the newest"
        assert 0 not in shown, "the oldest journal arrived — the window reads from the wrong end"

    async def test_it_says_how_many_it_left_and_how_to_reach_them(self) -> None:
        out = await _call(_ticket(120))
        shown = _shown(out)

        # `count` is the attribute this tool already had for "how many journals exist"; the
        # window adds `shown`/`from`/`next_offset` beside it rather than a second name for it.
        assert 'count="120"' in out
        assert f'next_offset="{len(shown)}"' in out, out[:400]
        # Before the journals, not after: a truncating client cuts the end.
        assert out.index("next_offset") < out.index("J119-MARKER")

    async def test_the_offset_continues_where_the_last_call_stopped(self) -> None:
        first = _shown(await _call(_ticket(120)))
        second = _shown(await _call(_ticket(120), offset=len(first)))

        assert second, "the continuation returned no journals"
        assert second[0] == first[-1] - 1, (
            f"the second window starts at J{second[0]} after the first ended at J{first[-1]}"
        )
        assert not set(first) & set(second), "the two windows overlap"

    async def test_an_offset_past_the_end_says_so_rather_than_answering_empty(self) -> None:
        out = await _call(_ticket(5), offset=99)

        assert "99" in out and "5" in out
        assert _shown(out) == []


@pytest.mark.asyncio
class TestASmallTicket:
    """The control. Without it, a tool that windowed EVERYTHING to nothing would satisfy the
    class above, and every ordinary ticket would arrive as a fragment with a notice."""

    async def test_a_short_history_arrives_whole_and_unannotated(self) -> None:
        out = await _call(_ticket(3))

        assert _shown(out) == [2, 1, 0]
        # No window notice at all: an entry that fits must read as it did before, or readers
        # learn to skip a header that is usually noise.
        assert "next_offset" not in out

    async def test_a_ticket_with_no_history_still_explains_itself(self) -> None:
        ticket = _ticket(0)
        out = await _call(ticket)

        assert "DESCRIPTION-MARKER" in out
        assert "no change history" in out


@pytest.mark.asyncio
class TestHowTheStatusIsClassified:
    """The status NAME is a display string; whether the ticket is finished is a separate fact.

    «Проверка заказчиком» is the status of 200 of 476 tickets on one production source, and it
    reads as neither open nor done. Until the tracker's own classification travelled, an agent
    distilling that ticket guessed — and a guess is indistinguishable from knowledge in
    everything it writes afterwards.
    """

    async def test_a_closed_ticket_says_so(self) -> None:
        out = await _call({**_ticket(1), "status_id": 9, "status_is_closed": True})

        assert 'closed="true"' in out

    async def test_an_open_ticket_says_so(self) -> None:
        """The control: an attribute that is always "true" would satisfy the test above."""
        out = await _call({**_ticket(1), "status_id": 9, "status_is_closed": False})

        assert 'closed="false"' in out

    async def test_an_unclassified_status_carries_no_attribute_at_all(self) -> None:
        """A ticket projected before this shipped — or from a key that may not read the
        tracker's vocabulary — has no classification. `closed="false"` there would claim it
        is open, which nobody measured; absence says nobody knows."""
        out = await _call(_ticket(1))

        assert "closed=" not in out
