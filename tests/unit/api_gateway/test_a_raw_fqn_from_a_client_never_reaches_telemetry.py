"""A client posts identifiers as text; the gateway is where they stop being text.

`knowledge_rendered` is the first CLIENT-origin event whose payload carries FQNs, and
that makes the gateway the only place the identifier rule (AM-2.2) can be applied to
it. Its neighbour `knowledge_delivered` is SERVER-origin and hashes its own, because
the server produced them. This one cannot: mcp-server renders it, but it reaches the gateway from
the hook on the developer's machine (the program's `knowledge-render-report`) as client input, and a
second copy of the rule there would be a second copy of a security rule — the exact
argument `telemetry_delivery`'s docstring already makes about bash.

## What a leak would cost

A knowledge FQN's tail is a title slug, which is project content, and the standing
contract on this table is that no row contains any. So "the hook sends raw and the
gateway hashes" is not a convenience: the raw form must not survive the hop, and the
check below is written on the raw TAIL rather than on the whole string, because a
sanitiser that hashed the tail and left the string prefixed with it would pass an
equality assertion and still have leaked.

## Why the gate is derived and not a list

The route must not learn WHICH keys hold identifiers — a per-type branch there is a
registry that the author of event type N+1 does not open. It asks the vocabulary
(`identifier_keys_for`), so the gate asks the vocabulary too: every CLIENT-postable
type, every identifier key it declares. A type added next year is covered without
anyone remembering this file, and a key added to an existing type fails here rather
than leaking quietly.

## Reverted controls, run 2026-09-08

* Sanitiser removed from the route → **7 failed, 4 passed**. The four survivors are the
  ones that assert what must NOT change (the untouched non-identifier key, the empty
  tier that stays empty) and the two that call the function directly — so the route
  half and the function half each have their own discriminating input.
* Dedup widened from within-a-key to across-keys → **1 failed, 10 passed**, and the one
  is `test_a_nested_key_is_not_emptied_by_its_container`. That is the whole reason that
  test exists: `addressed` is a subset of `delivered`, so a cross-key dedup empties it
  while every other assertion in this file stays green.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.telemetry.v1 import RecordClientHookEventResponse
from ai_council_shared.hook_events import HookEvent, HookEventOrigin
from ai_council_shared.telemetry.identifiers import (
    MAX_IDENTIFIERS_PER_EVENT,
    safe_identifier,
)
from api_gateway.telemetry_delivery import sanitise_client_payload
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.routes.test_telemetry import _make_app, _make_pool

PROJECT = "a1000000-0000-4000-8000-000000000001"
SLUG = "why-the-agent-worker-exists"
RAW = f"{PROJECT}::knowledge/note/{SLUG}"
RAW_TWO = f"{PROJECT}::knowledge/decision/{SLUG}-two"


def _fqn(n: int) -> str:
    return f"{PROJECT}::knowledge/note/entry-number-{n}"


async def _post(payload: dict[str, str], *, event_type: str) -> dict[str, str]:
    """POST one hook event and return the payload the gateway forwarded."""
    stub = AsyncMock()
    stub.record_client_hook_event = AsyncMock(
        return_value=RecordClientHookEventResponse(),
    )
    app = _make_app(_make_pool(telemetry_stub=stub))
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/v1/telemetry/hook-events",
            json={
                "session_id": "sess-1",
                "event_type": event_type,
                "payload": payload,
            },
        )
    assert resp.status_code == 200, resp.text
    return dict(stub.record_client_hook_event.call_args[0][0].payload)


@pytest.mark.asyncio
async def test_a_raw_fqn_posted_by_a_client_is_hashed_before_it_is_forwarded() -> None:
    sent = await _post(
        {
            "project_id": PROJECT,
            "delivery_id": "d-1",
            "whole": f"{RAW},{RAW_TWO}",
        },
        event_type="knowledge_rendered",
    )

    assert sent["whole"] == f"{safe_identifier(RAW)},{safe_identifier(RAW_TWO)}"
    # On the TAIL, not on the whole string: a sanitiser that appended a digest to the
    # raw form would satisfy the line above and still have shipped the title.
    assert SLUG not in "".join(sent.values())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_type", "key"),
    [
        (event.value, key)
        for event in HookEvent
        if event.origin is HookEventOrigin.CLIENT
        for key in event.identifier_keys
    ],
)
async def test_every_declared_identifier_key_is_sanitised(
    event_type: str, key: str,
) -> None:
    """Derived from the vocabulary, so a type or key added later is covered here.

    The payload also carries whatever else this type cannot mean anything without
    (`required_keys`), because the route refuses an event missing one of those before it
    is forwarded — and the subject here is the sanitiser, not completeness. Taken from
    the vocabulary for the same reason the parametrisation is: a requirement added to a
    type later must not turn this test red for a reason it is not about.
    """
    required = {
        other: PROJECT if other == "project_id" else RAW_TWO
        for other in HookEvent(event_type).required_keys
        if other != key
    }
    sent = await _post({key: RAW, **required}, event_type=event_type)
    assert sent[key] == safe_identifier(RAW)
    assert SLUG not in sent[key]


@pytest.mark.asyncio
async def test_a_key_that_holds_no_identifier_is_forwarded_untouched() -> None:
    """The positive control: hashing everything would also pass every test above.

    `file_path` is a raw relative path and is deliberately carried as one (AF-115 /
    AF-D1). If this goes red, the sanitiser stopped asking the vocabulary and started
    guessing.
    """
    sent = await _post({"file_path": "/src/main.py"}, event_type="file_read")
    assert sent == {"file_path": "/src/main.py"}


@pytest.mark.asyncio
async def test_a_value_the_identifier_rule_refuses_is_dropped_not_forwarded() -> None:
    """A branch name and a bare code FQN are refused outright, never hashed (ADR-061)."""
    sent = await _post(
        {"whole": f"feat/ACME-4412-customer-migration,file/ai-council/ui/src/App.tsx,{RAW}"},
        event_type="knowledge_rendered",
    )
    assert sent["whole"] == safe_identifier(RAW)
    assert "ACME" not in sent["whole"]
    assert "ui/src" not in sent["whole"]


@pytest.mark.asyncio
async def test_a_repeat_within_one_tier_is_one_delivery() -> None:
    sent = await _post({"whole": f"{RAW},{RAW},{RAW_TWO}"}, event_type="knowledge_rendered")
    assert sent["whole"] == f"{safe_identifier(RAW)},{safe_identifier(RAW_TWO)}"


@pytest.mark.asyncio
async def test_a_tier_the_render_left_empty_still_says_so() -> None:
    """Absent and empty are different facts, and the rollup reads the difference.

    An empty `not_shown` means the render named everything; a missing one means this
    client never reported that tier. Dropping the key would make a complete report
    indistinguishable from a partial one.
    """
    sent = await _post(
        {"whole": RAW, "not_shown": ""}, event_type="knowledge_rendered",
    )
    assert sent["not_shown"] == ""


def test_the_tiers_of_one_report_cannot_flood_a_partition() -> None:
    """One event, one cap — and the budget is spent in the order the tiers are declared.

    Blind spot, stated here because this is where the truncation happens: a report cut
    by this cap makes the four counts an UNDER-count of what was rendered, so the
    reader's `hook_count - reported` residual over-states "no report arrived". The cap
    is the same one every other identifier producer uses; a delivery wide enough to hit
    it is already past the point where per-entry attribution says anything.
    """
    over = MAX_IDENTIFIERS_PER_EVENT + 10
    out = sanitise_client_payload(
        "knowledge_rendered",
        {
            "whole": ",".join(_fqn(n) for n in range(over)),
            "not_shown": ",".join(_fqn(n) for n in range(over, over * 2)),
        },
    )
    kept = [v for v in (out["whole"], out["not_shown"]) if v]
    assert sum(len(v.split(",")) for v in kept) == MAX_IDENTIFIERS_PER_EVENT
    # Declared order is priority order: the expensive tier survives the cut whole.
    assert len(out["whole"].split(",")) == MAX_IDENTIFIERS_PER_EVENT
    assert out["not_shown"] == ""


def test_a_nested_key_is_not_emptied_by_its_container() -> None:
    """Dedup is WITHIN a key, never across them, because keys may nest.

    `addressed` is by construction a subset of `delivered`. A sanitiser deduplicating
    across keys — the obvious reading of "one delivery, one identifier" — would empty
    it entirely, and every other test in this file would stay green.
    """
    out = sanitise_client_payload(
        "knowledge_delivered",
        {"delivered": f"{RAW},{RAW_TWO}", "addressed": RAW},
    )
    assert out["delivered"] == f"{safe_identifier(RAW)},{safe_identifier(RAW_TWO)}"
    assert out["addressed"] == safe_identifier(RAW)
