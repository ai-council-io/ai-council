"""A delivery and the render that showed it must be joinable — lever 4, server side.

`knowledge_delivered` is written when this route BUILDS a response. The renderer on the other
end then decides, per entry, whether it becomes a body, a quote, a name, or nothing — and the
client may evict the lot. Measured over 1 429 delivery/render pairs: 819 confirmably shown
(57 %), 314 provable ghosts (21 %), 296 unestablished. So the two records exist and there was
no key to put them beside each other.

The key is minted here, in the response, because this is the only hop that sees both: it writes
the delivery row and it answers the hook that will render it. Deriving one instead — session id
plus a timestamp, say — was rejected: two Reads in the same second under one session are
ordinary, and a derived key would silently fold them into one delivery.

WHAT TURNS THESE RED (run, not asserted from reading): drop `delivery_id` from the payload dict
in `_record_context_delivery`, and the first two fail. Return `None` from it instead of the id,
and the route tests fail. Put the id in the response unconditionally, and the negative control
fails — which is the one that matters, since an id with no delivery row behind it is an orphan
the rollup can never match.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import pytest
from ai_council_proto.ai_council.telemetry.v1 import RecordClientHookEventRequest
from ai_council_shared.hook_events import HookEvent
from ai_council_shared.knowledge_redelivery import delivery_key
from api_gateway.routes.conventions import (
    _record_context_delivery,
    get_context_for_path,
    router,
)
from fastapi.routing import APIRoute, serialize_response
from graph_service.domain.context import get_context_for_path as produce_context
from pydantic import create_model
from starlette.requests import Request

from tests.unit.test_graph_service.context_repository import context_repository

PROJECT = "a1000000-0000-4000-8000-000000000001"
KNOWLEDGE_A = f"{PROJECT}::knowledge/decision/2a2a7b4d8edc4ef595211322c22a62c4"


class _FakeState:
    def __init__(self, **kwargs: object) -> None:
        self.__dict__.update(kwargs)


async def _record(
    sink: list[RecordClientHookEventRequest], request: RecordClientHookEventRequest,
) -> None:
    sink.append(request)


def _request(
    sink: list[RecordClientHookEventRequest],
    *,
    context: dict[str, Any] | None = None,
    **state: object,
) -> Request:
    """A REAL Starlette request over a fake app — the route reaches through both states."""
    telemetry = _FakeState(record_client_hook_event=lambda req: _record(sink, req))

    async def _context(_req: object) -> _FakeState:
        # graph-service answers with a proto carrying a JSON string, and `graph_json_read`
        # decodes it. Handing the route a bare dict would test a shape the wire never has.
        return _FakeState(json_payload=json.dumps(context or {}))

    pool = _FakeState(
        telemetry=telemetry,
        graph=_FakeState(get_context_for_path=_context),
    )
    app = _FakeState(state=_FakeState(grpc_pool=pool))
    return Request(
        {"type": "http", "method": "GET", "headers": [], "app": app, "state": state},
    )


async def _drain() -> None:
    from api_gateway.routes.conventions import _DELIVERY_TASKS

    while _DELIVERY_TASKS:
        await asyncio.gather(*tuple(_DELIVERY_TASKS), return_exceptions=True)


@pytest.fixture(autouse=True)
def _no_leftover_tasks() -> Iterator[None]:
    from api_gateway.routes.conventions import _DELIVERY_TASKS

    _DELIVERY_TASKS.clear()
    yield
    _DELIVERY_TASKS.clear()


# ---------------------------------------------------------------------------
# The recorder mints it and puts it on the row
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_delivery_row_carries_the_id_the_recorder_returns() -> None:
    """One value, returned to the caller AND written to the row it names.

    Two independent mints would give the hook an id no delivery row carries, and the
    render report would join to nothing — a row that reads as "never rendered", which is
    the exact conclusion this whole change exists to stop being wrong.
    """
    sent: list[RecordClientHookEventRequest] = []
    request = _request(sent, user_id="u-1", company_id="c-1")

    delivery_id = _record_context_delivery(
        request, PROJECT, {"knowledge": [{"fqn": KNOWLEDGE_A}]}, "sess-1",
    )
    await _drain()

    assert len(sent) == 1
    assert delivery_id
    assert sent[0].payload["delivery_id"] == delivery_id
    allowed = HookEvent.KNOWLEDGE_DELIVERED.payload_keys
    assert set(sent[0].payload) <= allowed, (
        f"keys {sorted(set(sent[0].payload) - allowed)} are not in the allowlist, so "
        "telemetry-service will drop them and the row will look empty"
    )


@pytest.mark.asyncio
async def test_two_deliveries_in_one_session_are_two_ids() -> None:
    """Two Reads a second apart under one session are ordinary, not a collision."""
    sent: list[RecordClientHookEventRequest] = []
    request = _request(sent, user_id="u-1")
    payload = {"knowledge": [{"fqn": KNOWLEDGE_A}]}

    first = _record_context_delivery(request, PROJECT, payload, "sess-1")
    second = _record_context_delivery(request, PROJECT, payload, "sess-1")
    await _drain()

    assert first and second and first != second
    assert {e.payload["delivery_id"] for e in sent} == {first, second}


@pytest.mark.asyncio
async def test_a_delivery_that_was_not_recorded_has_no_id() -> None:
    """No row, no id. The negative control, and the one that keeps the join honest.

    Both branches that decline to record — nothing delivered, and no session to attribute
    it to — must return nothing, or the hook reports a render against a delivery that was
    never written.
    """
    sent: list[RecordClientHookEventRequest] = []
    request = _request(sent, user_id="u-1")

    assert not _record_context_delivery(request, PROJECT, {"knowledge": []}, "sess-1")
    assert not _record_context_delivery(
        request, PROJECT, {"knowledge": [{"fqn": KNOWLEDGE_A}]}, "",
    )
    await _drain()

    assert sent == []


# ---------------------------------------------------------------------------
# ...and the route hands it back, so the renderer can echo it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_route_returns_the_same_id_it_recorded() -> None:
    """The response is what the hook reads; the row is what the rollup reads.

    An extra key survives to the client because the model FastAPI infers from this route's
    `-> dict[str, Any]` is permissive — not, as this docstring said until 2026-09-09, because
    the route declares no model at all. `TestTheSchemaBetweenThemAdmitsEveryKey` below holds
    that half; this one only asks whether the handler returns the id it recorded.
    """
    sent: list[RecordClientHookEventRequest] = []
    request = _request(
        sent, context={"knowledge": [{"fqn": KNOWLEDGE_A}]}, user_id="u-1",
    )

    result = await get_context_for_path(request, PROJECT, path="a.py", session_id="sess-1")
    await _drain()

    assert len(sent) == 1
    assert result["delivery_id"] == sent[0].payload["delivery_id"]


@pytest.mark.asyncio
async def test_the_withheld_addresses_survive_the_route() -> None:
    """graph-service names the entries it held back; the hook prints those names.

    Between the two sits this route. This test asks only whether the handler HANDS THE KEY
    BACK: it calls the handler directly, so the routing layer never runs and the schema that
    could drop the key on the way out is not exercised at all. That is the separate question,
    with the separate instrument, in `TestTheSchemaBetweenThemAdmitsEveryKey` below.

    The rows are addresses, never bodies. Withholding exists to stop re-spending the channel
    on what the session already holds, so a row carrying `content` through this hop would
    re-deliver exactly what was withheld — hence the assertion on the row's keys, not only on
    its presence.
    """
    sent: list[RecordClientHookEventRequest] = []
    withheld = [{
        "fqn": f"{PROJECT}::knowledge/note/c1a39153e1d940d9b0de7112d99dd51d",
        "title": "an entry this session already holds",
        "type": "note",
    }]
    request = _request(sent, context={
        "knowledge": [{"fqn": KNOWLEDGE_A}],
        "withheld_knowledge": 1,
        "withheld": withheld,
    }, user_id="u-1")

    result = await get_context_for_path(request, PROJECT, path="a.py", session_id="sess-1")
    await _drain()

    assert result["withheld"] == withheld, (
        "the addresses of the withheld entries died at the gateway — the hook can only "
        "print a count, and a count is not a road back"
    )
    assert result["withheld_knowledge"] == 1, "the count for a hook predating the rows"
    assert set(result["withheld"][0]) == {"fqn", "title", "type"}, (
        "a withheld row grew a body on the way through"
    )


@pytest.mark.asyncio
async def test_a_response_with_nothing_to_record_carries_no_id() -> None:
    """The common case — a file with no bound context — must stay exactly as it was."""
    sent: list[RecordClientHookEventRequest] = []
    request = _request(sent, context={"knowledge": []}, user_id="u-1")

    result = await get_context_for_path(request, PROJECT, path="a.py", session_id="sess-1")
    await _drain()

    assert "delivery_id" not in result
    assert sent == []


@pytest.mark.asyncio
async def test_the_route_still_answers_when_telemetry_is_absent() -> None:
    """This route sits on the hook's critical path for every Read and every edit.

    A missing pool, an unreachable telemetry-service, a failed emit — none may cost the
    caller its context, and none may raise. Without the pool no row is written, so there
    is no id to hand back either.
    """
    request = Request({
        "type": "http", "method": "GET", "headers": [],
        "app": _FakeState(state=_FakeState(
            grpc_pool=_FakeState(graph=_FakeState(
                get_context_for_path=lambda _req: _answer(),
            )),
        )),
        "state": {"user_id": "u-1"},
    })

    result = await get_context_for_path(request, PROJECT, path="a.py", session_id="sess-1")

    assert result["knowledge"]
    assert "delivery_id" not in result


async def _answer() -> _FakeState:
    return _FakeState(json_payload=json.dumps({"knowledge": [{"fqn": KNOWLEDGE_A}]}))


# ---------------------------------------------------------------------------
# ...and the schema in between admits it, which is NOT the same question
# ---------------------------------------------------------------------------


async def _producer_envelope(*, rich: bool = False) -> dict[str, Any]:
    """Every key that crosses this hop, taken from the code that MINTS them.

    Two producers, because two pieces of code put keys on this payload: graph-service's
    domain function builds the envelope, and the route adds `delivery_id` on its way out.
    A gate that listed the keys instead would be written by whoever forgot one, and would
    forget the same one — so the list is computed, and a key added upstream fails this
    file on the day it is added.

    `held` is set deliberately: `withheld` and `withheld_knowledge` exist only
    on a response that held something back, and a scenario that never withholds cannot tell
    a schema that drops them from one that carries them.

    `rich` fills every collection the producer gathers. ONE scenario proves the key set only
    while the producer seeds every key in a literal, which it does today — measured by session
    `ai-council-4f` over the function's AST: ten seeded keys, ten written keys, both set
    differences empty, so the envelope's shape is scenario-independent. That is a property of
    how the producer happens to be WRITTEN, not one anybody declared, and the next key will
    arrive the natural way — `if rows: result["new_key"] = ...`, beside the code that computes
    it rather than in a literal a hundred lines up. The empty arm would then never mint it, and
    a narrowed model that drops it would pass. So both arms run, and
    `test_the_two_arms_mint_the_same_keys` goes red the day they stop agreeing.

    `produce_context` is graph-service's `get_context_for_path`, aliased because the ROUTE
    imported above carries the same name — a gate that derived its expectations from the
    consumer would be worth nothing.

    The repository answers by the QUERY it is asked, and refuses one it was not told about: a
    fixture keyed by call order breaks with a bare `StopIteration` the day the producer asks one
    query more, and says nothing about which. (`ai-council-4f` named that fragility; ADR-186 was
    the day it happened — the path resolution moved to `file_scope`.)
    """
    fqn = f"{PROJECT}::knowledge/decision/b475856c86ed4cb6b8e9bf435a947a96"
    file_fqn = f"{PROJECT}::file/src/main.py"
    module_fqn = f"{PROJECT}::python_module/src.main"
    repo = context_repository(
        PROJECT, path="src/main.py", file_fqn=file_fqn, modules=[module_fqn],
        # entity rules, through the file's module
        bound_rules=[{
            "at": module_fqn, "fqn": f"{PROJECT}::convention/thin-gateway", "name": "thin-gateway",
            "description": "d", "severity": "must", "category": "architecture", "rank": 0,
        }] if rich else [],
        arch=[{"group_name": "Core", "style": "layered"}] if rich else [],
        smells=[{
            "type": "god_component", "severity": "high", "entity_fqn": file_fqn,
            "description": "d", "start_line": 4,
        }] if rich else [],
        findings=[{
            "source": "sonarqube", "kind": "S1481", "severity": "critical", "message": "m", "line": 7,
        }] if rich else [],
        knowledge_rows=[{"fqn": fqn, "type": "decision", "title": "t", "content": "body",
                         "content_hash": "v1", "candidates": 9}],
        cochange=[{"path": "src/other.py", "strength": 0.8, "co_changes": 3}] if rich else [],
    )
    envelope = await produce_context(
        repo, PROJECT, "src/main.py", held={delivery_key(fqn, "v1")},
    )
    assert envelope["withheld"], "the scenario stopped withholding — it proves nothing now"
    if rich:
        empty_collections = [
            name for name in
            ("conventions", "architecture_group", "smells", "findings", "co_change")
            if not envelope[name]
        ]
        assert not empty_collections, (
            f"the rich arm is empty at {empty_collections} — it is the empty arm twice over, "
            "and the two-arm comparison below cannot see a conditionally minted key"
        )
        # Four of those five sections defend themselves against a misspelt fixture key without
        # anyone intending it: `smells`, `findings` and `co_change` drop a row whose lead field
        # is falsy (`if r.get("type")` and friends), and the arch group is only written `if
        # name`. Every read is `r.get(k, "")`, so a wrong key raises nothing — it becomes `""`,
        # the row is dropped, the collection empties and the guard above fires.
        #
        # `conventions` is built by a comprehension with NO filter, so a row of empty strings
        # counts as one convention and the guard is satisfied by nothing at all. It is also the
        # only section where a row landing on the wrong query would survive: the three gathered
        # reads consume `side_effect` in argument-evaluation order, and a smell row arriving
        # here would be five empty strings rather than a failure. Hence one field asserted by
        # value. Read off `ENTITY_CONVENTIONS_FOR_FQNS_CYPHER` (`domain/conventions.py:241`),
        # which projects `fqn, name, description, severity, category` — the producer's side of
        # the seam, not the consumer's `r.get(...)` calls, which cannot contradict a fixture
        # derived from them. Blind spot named by session `ai-council-4f`.
        assert envelope["conventions"][0]["name"] == "thin-gateway", (
            "the convention row arrived empty or from another query — this section has no "
            "truthiness filter, so it is the one place a misspelt or misrouted fixture key "
            "produces a full-looking collection of empty strings"
        )
    return {**envelope, "delivery_id": "d-1"}


def _context_route() -> APIRoute:
    for route in router.routes:
        if getattr(route, "endpoint", None) is get_context_for_path:
            assert isinstance(route, APIRoute)
            return route
    pytest.fail("the context-for-path route is no longer on this router")


class TestTheSchemaBetweenThemAdmitsEveryKey:
    """The route filters the payload, and it does so through a model NOBODY WROTE.

    The three tests above ask whether the handler returns a key. This asks the separate
    question the neighbouring measurement (`knowledge/decision/6b26d93655c64f02a20e302f0b29bd58`)
    says is separate: whether the schema on the way out carries it. They call the handler
    directly, so the routing layer never executes and no change to it can turn them red.

    And the earlier docstrings here were wrong about which property holds it up. Read off
    the live router:

        /api/v1/projects/{project_id}/context-for-path -> response_model dict[str, Any]

    FastAPI INFERS that from the `-> dict[str, Any]` return annotation, so grepping the
    route for `response_model` finds nothing while a model is nonetheless in force —
    `a-runtime-default-is-part-of-the-call-and-invisible-to-enumeration`, exactly. The keys
    survive because the inferred model is permissive, not because there is none.

    Which moves the hazard. Measured over three arms:

        -> dict[str, Any]  (today)     knowledge, withheld, withheld_knowledge
        -> SomeModel       (narrowed)  knowledge,           withheld_knowledge   <- addresses die
        no annotation      (control)   knowledge, withheld, withheld_knowledge

    The middle arm is not somebody adding a `response_model` on purpose — that is visible and
    reviewed. It is somebody TYPING THE RETURN VALUE, which reads as tidying up, which pyright
    encourages, and which degrades precisely into the original defect: the count survives, the
    addresses vanish, and the hook prints a number with no road back.

    Provenance: found by session `mcp-server-session-attribution`, which also found that my
    own mutation (`result.pop("withheld")` in the handler body) proved the body kept the key
    and said nothing about the schema. Re-measured here before writing this.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("rich", [False, True], ids=["empty", "rich"])
    async def test_every_key_the_producer_sends_survives_the_response_model(
        self, rich: bool,
    ) -> None:
        payload = await _producer_envelope(rich=rich)
        field = _context_route().response_field
        assert field is not None, "no response field — the arms below cannot discriminate"

        out = await serialize_response(field=field, response_content=dict(payload))

        assert not set(payload) - set(out), (
            f"the response model drops {sorted(set(payload) - set(out))} on the way out — "
            "the hook receives a payload the producer did not send, and nothing failed"
        )

    @pytest.mark.asyncio
    async def test_the_two_arms_mint_the_same_keys(self) -> None:
        """The assumption the test above rests on, executed instead of believed.

        Its sufficiency is a property of the PRODUCER: one scenario can prove the shape only
        because every key is seeded in a literal, so no key is conditional on rows being
        present. The day someone adds `if rows: result["new_key"] = ...` — the natural place,
        next to the code that computes it — the empty arm stops minting that key, the
        subtraction above is computed over a payload that lacks it, and a model that drops it
        is green. That is the original defect walking back in through a door the schema
        assertion does not watch.

        Raised by session `ai-council-4f` after measuring the current shape; the measurement is
        what says the assumption holds TODAY, and this is what says so tomorrow.
        """
        empty = set(await _producer_envelope())
        rich = set(await _producer_envelope(rich=True))

        assert empty == rich, (
            "the envelope's key set now depends on what the repository returned: "
            f"only-when-empty {sorted(empty - rich)}, only-when-populated "
            f"{sorted(rich - empty)}. Each schema assertion above then covers one shape, and "
            "the key minted in the other is unguarded — give the conditional key its own arm"
        )

    @pytest.mark.asyncio
    async def test_a_narrowed_return_annotation_would_take_the_addresses(self) -> None:
        """The positive control, with the answer known before the run.

        Without it this file cannot tell "the model admits everything" from "serialisation
        never drops anything", and the assertion above would be green against any model at
        all — including one that has stopped filtering because the mechanism broke.
        """
        payload = await _producer_envelope()
        # Typed `dict[str, Any]` rather than inlined: `**` of a concretely-typed mapping is
        # matched against every keyword `create_model` declares (`__config__`, `__base__`,
        # `__module__`, ...), and pyright reports eight errors for one call.
        field_definitions: dict[str, Any] = {
            key: (Any, None) for key in payload if key != "withheld"
        }
        narrowed = create_model("NarrowedByTidyingUp", **field_definitions)
        route = APIRoute("/probe", lambda: None, response_model=narrowed)
        assert route.response_field is not None

        out = await serialize_response(
            field=route.response_field, response_content=dict(payload),
        )

        assert "withheld" not in out, (
            "a model that does not declare `withheld` kept it anyway — this control cannot "
            "fail, so the test above is not measuring the schema"
        )
        assert "withheld_knowledge" in out, (
            "control: the count must survive the narrowing, or the two arms differ in more "
            "than the one key and the comparison says nothing"
        )
