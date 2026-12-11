"""Hook-delivered knowledge counts too (AM-2.3.c).

The access aggregate only saw MCP tool calls, so an entry that reaches an agent
through the Read hook — `context.sh` fetching `context-for-path` and injecting the
result — looked unread. That is the larger channel for conventions and knowledge in
normal work, so the aggregate was systematically under-counting exactly the
deliveries the product is proudest of.

## Why the server records it rather than the hook

Three reasons, in order of weight:

* **The rule lives in one place.** Identifiers must be sanitised per AM-2.2, and
  that rule is Python with tests. Hashing in bash would put a second copy of it in
  a language with no tests, and two copies of a security rule drift.
* **The client cannot be trusted to report, and does not need to be.** The server
  produced the payload; it knows what it sent.
* **It matches how tool calls are already counted** — at the boundary, on what was
  RETURNED, not on what the agent was later observed to read.

The known imprecision is stated rather than hidden: this counts what was DELIVERED
to the hook, and the hook can still fail to inject it (a formatter crash, now
declared per AM-1.6.b-1). `mcp_tool_call` has exactly the same property, so the two
sources agree in meaning, which matters more for a sum than either being perfect.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator

import pytest
from ai_council_proto.ai_council.telemetry.v1 import (
    ClientHookEventType,
    RecordClientHookEventRequest,
)
from ai_council_shared.hook_events import HookEvent, identifier_keys_for
from api_gateway.routes.conventions import _record_context_delivery
from api_gateway.telemetry_delivery import delivered_identifiers_from_context
from starlette.requests import Request

PROJECT = "a1000000-0000-4000-8000-000000000001"
KNOWLEDGE_A = f"{PROJECT}::knowledge/decision/2a2a7b4d8edc4ef595211322c22a62c4"
KNOWLEDGE_B = f"{PROJECT}::knowledge/note/adding-a-new-mcp-tool-required-telemetry-steps"
CONVENTION = f"{PROJECT}::convention/no-smart-api-gateway"
ENTITY = "file/ai-council/ui/src/features/chat/ChatInput.tsx"


def test_it_finds_the_knowledge_entries_the_payload_delivered() -> None:
    payload = {
        "knowledge": [
            {"fqn": KNOWLEDGE_A, "title": "one"},
            {"fqn": KNOWLEDGE_B, "title": "two"},
        ],
    }

    ids = delivered_identifiers_from_context(payload).identifiers

    assert len(ids) == 2
    joined = " ".join(ids)
    assert "knowledge/decision/" in joined
    assert "knowledge/note/" in joined


def test_a_title_slug_is_hashed_exactly_as_on_the_tool_path() -> None:
    """Same rule, same function — the whole reason this runs server-side."""
    ids = delivered_identifiers_from_context({"knowledge": [{"fqn": KNOWLEDGE_B}]}).identifiers

    assert "adding-a-new-mcp-tool" not in " ".join(ids)


def test_conventions_delivered_by_the_hook_are_counted_too() -> None:
    """The hook delivers rules as well as knowledge, and both are project content."""
    payload = {"conventions": [{"fqn": CONVENTION, "name": "No smart API gateway"}]}

    ids = delivered_identifiers_from_context(payload).identifiers

    assert len(ids) == 1
    assert "no-smart-api-gateway" not in ids[0]
    assert "::convention/" in ids[0]


def test_a_code_entity_in_the_payload_is_not_recorded() -> None:
    """The payload names the file it resolved; that is a path and stays out."""
    payload = {
        "entity": {"fqn": ENTITY},
        "smells": [{"fqn": ENTITY}],
        "knowledge": [{"fqn": KNOWLEDGE_A}],
    }

    ids = delivered_identifiers_from_context(payload).identifiers

    assert len(ids) == 1, f"a code entity was recorded: {ids}"
    assert "ui/src" not in " ".join(ids)
    assert "ChatInput" not in " ".join(ids)


def test_a_withheld_entry_is_not_recorded_as_delivered() -> None:
    """The property that keeps the redelivery filter from eating itself.

    graph-service withholds an entry this session was already handed, and now NAMES it so
    the reader can fetch it back. That name rides in the same payload as the delivered
    entries. If this function counted it, the ledger would be re-stamped on every turn, the
    twenty-minute window would never expire for it, and the entry would be suppressed
    forever — a suppression with no way out, caused by the notice that exists to give it
    one.

    It holds by construction: `_COUNTED_SECTIONS` is an allow-list, so a section nobody
    added is not read. That is exactly why it is asserted rather than trusted — the same
    property is what keeps `entity` and `smells` out, and it is invisible at the call site.

    The control is in the payload: the delivered entry beside it MUST still be counted, or
    a version that recorded nothing at all would pass.
    """
    payload = {
        "knowledge": [{"fqn": KNOWLEDGE_A, "title": "delivered"}],
        "withheld": [
            {"fqn": KNOWLEDGE_B, "title": "already held", "type": "note"},
            {"fqn": CONVENTION, "title": "not a knowledge row either", "type": ""},
        ],
        "withheld_knowledge": 2,
    }

    ids = delivered_identifiers_from_context(payload).identifiers

    assert len(ids) == 1, (
        f"a withheld entry was recorded as delivered: {ids} — its window would never "
        f"expire and it would be suppressed permanently"
    )
    assert ids == delivered_identifiers_from_context(
        {"knowledge": [{"fqn": KNOWLEDGE_A, "title": "delivered"}]},
    ).identifiers, "the control: the entry that WAS delivered must still be counted"


def test_the_entries_held_back_are_named_in_their_own_key() -> None:
    """What the response withheld travels too — apart from what it delivered.

    The feed is the admin's only view of a delivery, and until now a withheld entry appeared in
    it as nothing at all: the row carried `candidates: 4` and two delivered addresses, and the
    two the server had held back were a subtraction the reader had to do and could not name
    (measured 2026-10-15, scene 8 of the 0.1 film — 2.40 entries held back per file touch over
    the preceding week, 8 475 in all, named nowhere).

    Its own key rather than a flag on the delivered list, because the two answer different
    questions and one of them must not move: `delivered` is what the hook was handed, and
    `knowledge_access_daily` counts an impression per identifier in it.
    """
    payload = {
        "knowledge": [{"fqn": KNOWLEDGE_A, "title": "delivered"}],
        "withheld": [
            {"fqn": KNOWLEDGE_B, "title": "already held", "type": "note"},
            {"fqn": ENTITY, "title": "not an entry at all", "type": ""},
        ],
        "withheld_knowledge": 2,
    }

    held = delivered_identifiers_from_context(payload).withheld

    assert len(held) == 1, (
        f"the held-back entries did not reach their own key, or a code FQN did: {held}"
    )
    assert "ChatInput" not in " ".join(held), "a code path reached telemetry through `withheld`"
    assert delivered_identifiers_from_context(
        {"knowledge": [{"fqn": KNOWLEDGE_A, "title": "delivered"}]},
    ).withheld == [], "the control: a response that held nothing back names nothing"


def test_the_held_back_are_bounded_like_the_rest() -> None:
    """One response may not flood a partition, whichever list the identifiers are in."""
    payload = {
        "withheld": [
            {"fqn": f"{PROJECT}::knowledge/note/{i:032x}", "type": "note"} for i in range(300)
        ],
    }

    held = delivered_identifiers_from_context(payload).withheld

    assert 0 < len(held) <= 50, f"unbounded held-back list: {len(held)}"


def test_a_repeat_within_one_response_counts_once() -> None:
    payload = {
        "knowledge": [{"fqn": KNOWLEDGE_A}, {"fqn": KNOWLEDGE_A}],
        "conventions": [],
    }

    assert len(delivered_identifiers_from_context(payload).identifiers) == 1


def test_an_empty_context_delivers_nothing() -> None:
    """The common case on a file with no bound context — must stay cheap and silent."""
    assert delivered_identifiers_from_context({}).identifiers == []
    assert delivered_identifiers_from_context({"knowledge": [], "conventions": []}).identifiers == []


def test_a_malformed_payload_cannot_break_the_read() -> None:
    """This runs on the hook's critical path; it must never raise.

    The hook waits for `context-for-path` on every Read, so an exception here would
    turn a telemetry detail into a broken editing session.
    """
    for payload in (None, "text", 42, {"knowledge": "not a list"}, {"knowledge": [None, 7]}):
        assert delivered_identifiers_from_context(payload).identifiers == []


def test_it_is_bounded_like_the_tool_path() -> None:
    payload = {
        "knowledge": [
            {"fqn": f"{PROJECT}::knowledge/note/{i:032x}"} for i in range(300)
        ],
    }

    ids = delivered_identifiers_from_context(payload).identifiers

    assert 0 < len(ids) <= 50, f"unbounded identifier list: {len(ids)}"


# ---------------------------------------------------------------------------
# The seam itself (AF-25). Above this line the PURE FUNCTION is tested; the code
# that decides whether to emit, what to put in the event and what to do when the
# emit fails had no test at all — and it is the half that can lose deliveries, hold
# up a Read, or leak a key past the PII allowlist.
# ---------------------------------------------------------------------------


class _FakeState:
    def __init__(self, **kwargs: object) -> None:
        self.__dict__.update(kwargs)


def _request(telemetry: object | None, **state: object) -> Request:
    """A REAL Starlette request over a fake app.

    Not a stand-in object: `_record_context_delivery` reaches through
    `request.app.state` and `request.state`, and both are Starlette machinery. A
    hand-rolled double would agree with whatever the test expected rather than with
    what the framework does.
    """
    pool = None if telemetry is None else _FakeState(telemetry=telemetry)
    app = _FakeState(state=_FakeState(grpc_pool=pool))
    return Request(
        {"type": "http", "method": "GET", "headers": [], "app": app, "state": state},
    )


async def _record(
    sink: list[RecordClientHookEventRequest],
    request: RecordClientHookEventRequest,
) -> None:
    sink.append(request)


async def _drain() -> None:
    """Await every detached emit, so the assertions see a finished world."""
    from api_gateway.routes.conventions import _DELIVERY_TASKS

    while _DELIVERY_TASKS:
        await asyncio.gather(*tuple(_DELIVERY_TASKS), return_exceptions=True)


@pytest.fixture(autouse=True)
def _no_leftover_tasks() -> Iterator[None]:
    from api_gateway.routes.conventions import _DELIVERY_TASKS

    _DELIVERY_TASKS.clear()
    yield
    _DELIVERY_TASKS.clear()


@pytest.mark.asyncio
async def test_the_event_carries_the_proto_type_and_only_allowlisted_keys() -> None:
    """The payload's keys are checked against the VOCABULARY, not a list retyped here.

    telemetry-service strips whatever its allowlist does not name, so a key added
    here without being declared there does not fail — it silently vanishes, and the
    row is stored looking like a delivery that carried nothing.
    """
    sent: list[RecordClientHookEventRequest] = []
    telemetry = _FakeState(
        record_client_hook_event=lambda req: _record(sent, req),
    )
    request = _request(telemetry, user_id="u-1", company_id="c-1")

    _record_context_delivery(request, PROJECT, {"knowledge": [{"fqn": KNOWLEDGE_A}]}, "sess-1")
    await _drain()

    assert len(sent) == 1, "the delivery was not recorded"
    event = sent[0]
    assert event.event_type == ClientHookEventType.KNOWLEDGE_DELIVERED
    assert event.session_id == "sess-1"
    assert event.user_id == "u-1"
    assert event.company_id == "c-1"
    allowed = HookEvent.KNOWLEDGE_DELIVERED.payload_keys
    assert set(event.payload) <= allowed, (
        f"keys {sorted(set(event.payload) - allowed)} are not in the allowlist, so "
        "telemetry-service will drop them and the row will look empty"
    )
    assert event.payload["delivered"], "the identifiers never made it into the event"


@pytest.mark.asyncio
async def test_the_event_names_what_the_response_held_back() -> None:
    """Derived from the producer, never from a list retyped here.

    A key the vocabulary does not declare is stripped by telemetry-service without an error, so
    the two halves are asserted together: the event carries what the producer named, and the
    vocabulary declares the key it carries it in.
    """
    payload = {
        "knowledge": [{"fqn": KNOWLEDGE_A}],
        "withheld": [{"fqn": KNOWLEDGE_B, "title": "already held", "type": "note"}],
        "withheld_knowledge": 1,
    }
    sent: list[RecordClientHookEventRequest] = []
    telemetry = _FakeState(record_client_hook_event=lambda req: _record(sent, req))
    request = _request(telemetry, user_id="u-1", company_id="c-1")

    _record_context_delivery(request, PROJECT, payload, "sess-1")
    await _drain()

    assert len(sent) == 1, "the delivery was not recorded"
    expected = delivered_identifiers_from_context(payload)
    assert expected.withheld, "the fixture holds nothing back, so this test proves nothing"
    assert sent[0].payload["withheld"] == ",".join(expected.withheld)
    assert "withheld" in HookEvent.KNOWLEDGE_DELIVERED.payload_keys, (
        "the key is sent and not declared, so telemetry-service drops it and the row reads as a "
        "delivery that held nothing back"
    )
    assert "withheld" in identifier_keys_for(HookEvent.KNOWLEDGE_DELIVERED.value), (
        "the key holds entry addresses and is not declared as holding them, so the feed prints "
        "digests where a title belongs and the sanitiser lets a raw FQN through"
    )


@pytest.mark.asyncio
async def test_a_response_that_only_held_things_back_still_files_a_row() -> None:
    """The all-withheld response is the one most worth seeing, and it used to file nothing.

    `withheld_knowledge: 10` beside an empty `knowledge` list is the shape this whole mechanism
    was built from. A row is written for it now; `fold_day` keys on (company, fqn), so a row
    whose `delivered` is empty adds nothing to `knowledge_access_daily` and the impression counts
    do not move.
    """
    sent: list[RecordClientHookEventRequest] = []
    telemetry = _FakeState(record_client_hook_event=lambda req: _record(sent, req))
    request = _request(telemetry, user_id="u-1")

    _record_context_delivery(
        request, PROJECT,
        {
            "knowledge": [],
            "withheld": [{"fqn": KNOWLEDGE_B, "title": "already held", "type": "note"}],
            "withheld_knowledge": 1,
        },
        "sess-1",
    )
    await _drain()

    assert len(sent) == 1, "a response that held everything back left no trace at all"
    assert sent[0].payload["delivered"] == "", "it delivered nothing and must not claim otherwise"
    assert sent[0].payload["withheld"], "the entries it held back are named nowhere"


@pytest.mark.asyncio
async def test_nothing_is_emitted_when_the_response_delivered_nothing() -> None:
    """The common case — a file with no bound context. Must cost nothing."""
    sent: list[RecordClientHookEventRequest] = []
    telemetry = _FakeState(record_client_hook_event=lambda req: _record(sent, req))
    request = _request(telemetry, user_id="u-1")

    _record_context_delivery(request, PROJECT, {"knowledge": []}, "sess-1")
    await _drain()

    assert sent == []


@pytest.mark.asyncio
async def test_a_delivery_with_no_session_is_not_recorded_under_a_made_up_one() -> None:
    """`client_hook_event` is session-scoped by contract, and rightly so.

    An older hook that does not send `session_id` is simply not counted. The control
    case is the test above it: the same payload WITH a session does get recorded, so
    this is a session check and not a silent drop of everything.
    """
    sent: list[RecordClientHookEventRequest] = []
    telemetry = _FakeState(record_client_hook_event=lambda req: _record(sent, req))
    request = _request(telemetry, user_id="u-1")

    _record_context_delivery(request, PROJECT, {"knowledge": [{"fqn": KNOWLEDGE_A}]}, "")
    await _drain()

    assert sent == []


@pytest.mark.asyncio
async def test_the_route_does_not_wait_for_the_emit() -> None:
    """`context-for-path` sits on the hook's critical path for every Read.

    Probed with an emit that never finishes: if the recorder awaited it, the call
    below would not return. The control is the first test, where the same call with
    a fast emit does produce an event — so this proves detachment, not inertness.
    """
    started = asyncio.Event()

    async def _never_finishes(_req: object) -> None:
        started.set()
        await asyncio.Event().wait()

    telemetry = _FakeState(record_client_hook_event=_never_finishes)
    request = _request(telemetry, user_id="u-1")

    _record_context_delivery(request, PROJECT, {"knowledge": [{"fqn": KNOWLEDGE_A}]}, "s")

    from api_gateway.routes.conventions import _DELIVERY_TASKS

    assert _DELIVERY_TASKS, "no task was scheduled — the emit is inline"
    await asyncio.wait_for(started.wait(), timeout=1)
    for task in tuple(_DELIVERY_TASKS):
        task.cancel()
    await asyncio.gather(*tuple(_DELIVERY_TASKS), return_exceptions=True)


@pytest.mark.asyncio
async def test_a_broken_telemetry_service_cannot_break_the_read(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed emit is logged at WARNING and goes no further.

    WARNING rather than debug on purpose: a permanent misconfiguration (a new event
    type absent from telemetry-service's map, which fails closed by raising) hid
    behind a debug line once and cost a debugging cycle.
    """

    async def _explode(_req: object) -> None:
        raise RuntimeError("telemetry-service is down")

    telemetry = _FakeState(record_client_hook_event=_explode)
    request = _request(telemetry, user_id="u-1")

    with caplog.at_level(logging.WARNING, logger="api_gateway.routes.conventions"):
        _record_context_delivery(
            request, PROJECT, {"knowledge": [{"fqn": KNOWLEDGE_A}]}, "s",
        )
        await _drain()

    assert any(
        "context delivery telemetry failed" in record.getMessage()
        and record.levelno >= logging.WARNING
        for record in caplog.records
    ), "a dead telemetry-service was recorded below WARNING, or not at all"


@pytest.mark.asyncio
async def test_a_gateway_without_a_pool_records_nothing_and_does_not_raise() -> None:
    request = _request(None, user_id="u-1")

    _record_context_delivery(request, PROJECT, {"knowledge": [{"fqn": KNOWLEDGE_A}]}, "s")
    await _drain()


# ---------------------------------------------------------------------------
# A delivery record has to say not just WHAT was handed over, but in what form.
#
# It is the evidence a weighting rule learns from, and there are two ways an entry can be
# delivered and ignored: the link is wrong, or the link is right and the delivery said
# nothing about why it arrived. Measured 2026-08-23 across three sessions on one question —
# the second case is what happened to all of us, all night, with the answer in context. A
# rule that cannot tell them apart weakens the correct links for the channel's failure.
# ---------------------------------------------------------------------------


def test_an_addressed_delivery_is_recorded_as_such() -> None:
    from api_gateway.telemetry_delivery import delivered_identifiers_from_context

    result = delivered_identifiers_from_context({
        "knowledge": [
            {"fqn": KNOWLEDGE_A, "matched_by": ["provisional_until"]},
            {"fqn": KNOWLEDGE_B},
        ],
    })

    assert len(result.identifiers) == 2, "both were delivered"
    assert len(result.addressed) == 1, "only one of them said why it arrived"
    assert result.addressed[0] in result.identifiers, "addressed must be a subset"


def test_an_empty_anchor_list_is_not_an_address() -> None:
    """The common case for four months of edges, and the one that must not read as addressed.

    ``matched_by: []`` is what an entry linked before anchors were recorded carries. Counting
    it would make the whole corpus look addressed on the day the field shipped, and the ratio
    these rows exist to support would start life meaningless.
    """
    from api_gateway.telemetry_delivery import delivered_identifiers_from_context

    result = delivered_identifiers_from_context({
        "knowledge": [{"fqn": KNOWLEDGE_A, "matched_by": []},
                      {"fqn": KNOWLEDGE_B, "matched_by": [""]}],
    })

    assert len(result.identifiers) == 2
    assert result.addressed == []


def test_the_two_lists_cannot_drift_apart() -> None:
    """One pass over the payload, so ``addressed`` stays a subset under the cap too.

    A second independent function would have its own dedup and its own bound, and the first
    payload large enough to hit the cap would produce an ``addressed`` list containing
    identifiers absent from ``delivered`` — a ratio above one, from two correct functions.
    """
    from api_gateway.telemetry_delivery import delivered_identifiers_from_context

    result = delivered_identifiers_from_context({
        "knowledge": [
            {"fqn": f"{PROJECT}::knowledge/note/{i:032x}", "matched_by": ["anchor"]}
            for i in range(300)
        ],
    })

    assert 0 < len(result.identifiers) <= 50, "the cap still applies"
    assert set(result.addressed) <= set(result.identifiers), (
        "an addressed identifier that was never delivered gives a ratio above one"
    )
    assert len(result.addressed) == len(result.identifiers), (
        "every one of these carried an anchor, so the subset is the whole set"
    )


def test_the_choice_set_is_recorded_not_the_choice_alone() -> None:
    """Twelve were eligible, five were shown, and the seven have to be on the record."""
    from api_gateway.telemetry_delivery import delivered_identifiers_from_context

    result = delivered_identifiers_from_context({
        "knowledge": [
            {"fqn": KNOWLEDGE_A, "candidates": 12, "matched_by": ["a"]},
            {"fqn": KNOWLEDGE_B, "candidates": 12},
        ],
    })

    assert result.candidates == 12


def test_the_choice_set_is_read_once_not_summed() -> None:
    """It describes the delivery, and every row repeats it.

    Summing would report sixty candidates for a delivery of five out of twelve — a number
    with no referent, and the first thing built on it would conclude the limit is under five
    times the pressure it is actually under.
    """
    from api_gateway.telemetry_delivery import delivered_identifiers_from_context

    result = delivered_identifiers_from_context({
        "knowledge": [
            {"fqn": f"{PROJECT}::knowledge/note/{i:032x}", "candidates": 12}
            for i in range(5)
        ],
    })

    assert len(result.identifiers) == 5
    assert result.candidates == 12


def test_a_response_with_no_knowledge_claims_no_choice() -> None:
    """Zero is "there was nothing to choose from", and must not read as "nothing was passed
    over" for a delivery that never happened."""
    from api_gateway.telemetry_delivery import delivered_identifiers_from_context

    assert delivered_identifiers_from_context({"conventions": []}).candidates == 0


# ---------------------------------------------------------------------------
# Two kinds in one field produced two different wrong answers in one day.
#
# `candidates` counts knowledge; `delivered` counts knowledge AND conventions, so comparing
# them read as under-counting. Separately, session 0d's impression labelling scored 221
# convention impressions as "never seen" because its matcher looks for `[Knowledge/…]` while a
# convention renders as `[MUST] …` — which moved a measured effect from 12.6 points of spread
# to 2.5. Same cause, two readers, two wrong numbers. So the kinds are separated where they
# are WRITTEN: there will be more readers.
# ---------------------------------------------------------------------------


def test_each_delivered_identifier_says_what_kind_it_is() -> None:
    from api_gateway.telemetry_delivery import delivered_identifiers_from_context

    result = delivered_identifiers_from_context({
        "knowledge": [{"fqn": KNOWLEDGE_A}],
        "conventions": [{"fqn": CONVENTION}],
    })

    assert len(result.kinds) == len(result.identifiers)
    assert result.kinds == ["knowledge", "convention"], (
        "the kind must line up with the identifier it describes, positionally"
    )


def test_the_kinds_stay_in_step_under_the_cap() -> None:
    """Positional correspondence is the whole point; a short list is worse than none.

    A reader zipping the two would silently mis-attribute every identifier after the first
    divergence — the failure would look like data, not like a bug.
    """
    from api_gateway.telemetry_delivery import delivered_identifiers_from_context

    result = delivered_identifiers_from_context({
        "knowledge": [{"fqn": f"{PROJECT}::knowledge/note/{i:032x}"} for i in range(300)],
        "conventions": [{"fqn": f"{PROJECT}::convention/{i:032x}"} for i in range(300)],
    })

    assert len(result.kinds) == len(result.identifiers)


def test_candidates_counts_knowledge_and_says_so() -> None:
    """The exact misreading: a conventions-only delivery has no knowledge to choose among."""
    from api_gateway.telemetry_delivery import delivered_identifiers_from_context

    result = delivered_identifiers_from_context({
        "conventions": [{"fqn": CONVENTION}],
    })

    assert len(result.identifiers) == 1
    assert result.candidates == 0, "conventions are not knowledge candidates"
    assert result.kinds == ["convention"]
