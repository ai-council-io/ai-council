"""An event whose payload cannot mean anything is refused, not stored.

The stand's telemetry still holds the row this gate exists to stop:
``knowledge_recalled`` with ``{"recalled": "", "project_id": ""}`` — a recollection of
nothing, in no project, counted beside the real ones by every reader of that table.

The gateway accepted it because nothing asked the question. `sanitise_client_payload`
judges the FORM of each identifier and is silent about a payload that is empty after it
is done, which is also how the 2026-10-14 defect looked from here: the hook sent the
short fqn, `safe_identifier` refused it, and every row landed with `recalled: ""` under
a 200. So the check belongs AFTER sanitisation — before it, the same row passes.

Derived from the vocabulary rather than written per type (`required_payload_keys_for`),
for the reason the sanitiser's own gate gives: a per-type branch in the route is a
registry the author of event type N+1 does not open.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.telemetry.v1 import (
    RecordClientHookEventRequest,
    RecordClientHookEventResponse,
)
from ai_council_shared.hook_events import HookEvent, HookEventOrigin
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.routes.test_telemetry import _make_app, _make_pool

PROJECT = "a1000000-0000-4000-8000-000000000001"
ADDRESS = f"{PROJECT}::knowledge/note/why-the-agent-worker-exists"

#: Every CLIENT-postable type that declares keys it cannot mean anything without, and
#: every one of those keys. One parametrisation per (type, key) so a failure names the
#: key rather than the type.
REQUIRED = [
    (event.value, key)
    for event in HookEvent
    if event.origin is HookEventOrigin.CLIENT
    for key in event.required_keys
]

#: The control population: CLIENT types that declare none. They must keep accepting a
#: thin payload — a gate that refused everything would satisfy every test above it.
UNREQUIRING = [
    event.value
    for event in HookEvent
    if event.origin is HookEventOrigin.CLIENT and not event.required_keys
]


async def _post(
    payload: dict[str, str], *, event_type: str,
) -> tuple[int, str, RecordClientHookEventRequest | None]:
    """POST one hook event; return (status, body, what reached telemetry or None)."""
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
            json={"session_id": "sess-1", "event_type": event_type, "payload": payload},
        )
    forwarded = (
        stub.record_client_hook_event.call_args[0][0]
        if stub.record_client_hook_event.call_args
        else None
    )
    return resp.status_code, resp.text, forwarded


def _full(event_type: str) -> dict[str, str]:
    """A payload that satisfies this type's own requirements, whatever they are."""
    values = {"project_id": PROJECT}
    return {
        key: values.get(key, ADDRESS)
        for key in HookEvent(event_type).required_keys
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("event_type", "key"), REQUIRED)
async def test_an_event_missing_a_key_it_cannot_mean_anything_without_is_refused(
    event_type: str, key: str,
) -> None:
    payload = _full(event_type)
    del payload[key]

    status, body, forwarded = await _post(payload, event_type=event_type)

    assert status == 400, f"{event_type} without {key} was accepted: {body}"
    assert key in body, f"the refusal does not name the missing key: {body}"
    assert forwarded is None, "the row reached telemetry despite the refusal"


@pytest.mark.asyncio
@pytest.mark.parametrize(("event_type", "key"), REQUIRED)
async def test_a_key_left_empty_is_the_same_as_absent(event_type: str, key: str) -> None:
    """Empty is what a lost value looks like, and it is how the measured defect arrived.

    `recalled: ""` is not "no entry was recalled" — the hook only files this event when a
    hint went out. It is a value that was destroyed on the way, and a store that keeps it
    cannot tell the two apart afterwards.
    """
    payload = {**_full(event_type), key: ""}

    status, body, forwarded = await _post(payload, event_type=event_type)

    assert status == 400, f"{event_type} with an empty {key} was accepted: {body}"
    assert forwarded is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("event_type", "key"), REQUIRED)
async def test_a_value_the_identifier_rule_refuses_is_refused_as_absent(
    event_type: str, key: str,
) -> None:
    """The 2026-10-14 defect exactly: a short fqn that sanitisation empties.

    This is why the check runs after the sanitiser. Run before it, this payload passes
    and the row lands empty — which is the row now sitting in the stand's telemetry.
    """
    if key not in HookEvent(event_type).identifier_keys:
        # Only an identifier key can be emptied by sanitisation, which is the input this case
        # needs. Derived rather than naming `project_id`: that was the only such key when this
        # was written, and the next required key that is not an identifier — `outcome` on
        # `completion_checkpoint`, 2026-10-16 — turned the skip into a failure about a payload
        # this route cannot produce.
        pytest.skip(f"{key} is not an identifier key — nothing sanitises it away")
    payload = {**_full(event_type), key: "knowledge/note/8a499db5baf4429286df4062263f14aa"}

    status, _body, forwarded = await _post(payload, event_type=event_type)

    assert status == 400
    assert forwarded is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("event_type", "key"), REQUIRED)
async def test_a_complete_event_still_gets_through(event_type: str, key: str) -> None:
    """The positive control: the gate must not be a wall.

    Without this, every assertion above is satisfied by a route that refuses everything,
    and the mechanism the event exists for would be silently off.
    """
    status, body, forwarded = await _post(_full(event_type), event_type=event_type)

    assert status == 200, f"a complete {event_type} was refused: {body}"
    assert forwarded is not None
    assert dict(forwarded.payload).get(key), (
        f"{key} did not survive the hop it was required for: {dict(forwarded.payload)}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", UNREQUIRING)
async def test_a_type_that_requires_nothing_is_untouched(event_type: str) -> None:
    """The second control: types that declare no requirements keep their old behaviour.

    `file_read` with no `file_path`, a session boundary with an empty payload — thin, and
    legitimately so. A gate derived from the vocabulary must leave them exactly as they
    were, or it is not a declaration but a new rule for everyone.
    """
    status, body, forwarded = await _post({}, event_type=event_type)

    assert status == 200, f"{event_type} was refused although it requires nothing: {body}"
    assert forwarded is not None
