"""Every read behind `recommend_for_ticket` declares its failure (AM-1.6.b, AF-70).

The sibling of `test_every_section_declares_its_failure.py`, which polices the handlers in
`rag_service.enforcement`. Two files rather than one shared gate because the two modules
are moved by different work in parallel; the rule is identical and so is the mechanism.

The roster is DERIVED from the module, not restated: an author who forgets to declare a
failure in a new reader is exactly the author who would forget to add it to a list. And
the gate asserts the EFFECT — a marker exists when everything the reader talks to is dead —
rather than a return type, so a reader that legitimately carries its marker in a dict is
not forced to change shape to pass.

Why it matters more here than in a brief: the sentence this tool produces when a read
comes back empty is "this ticket has no resolved link to code", and a person acts on that
by not looking. An unreachable graph-service must never be able to produce it.
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from rag_service import ticket_advice
from rag_service.ticket_advice import TicketAdviceHandler


class _BoomStub:
    """A peer whose every RPC fails the way a real outage does."""

    def __getattr__(self, _name: str) -> Any:  # noqa: ANN401
        async def _fail(*_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
            raise ConnectionError("connection refused")

        return _fail


def _handler_classes() -> tuple[type, ...]:
    return tuple(
        member
        for name, member in vars(ticket_advice).items()
        if inspect.isclass(member)
        and name.endswith("Handler")
        and member.__module__ == ticket_advice.__name__
    )


_HANDLERS = _handler_classes()
#: The public entry point assembles an answer rather than reading one part of it; it has
#: its own end-to-end case below.
_ENTRY_POINTS = {"advise"}


def test_every_handler_in_the_module_is_on_the_roster() -> None:
    assert {cls.__name__ for cls in _HANDLERS} == {"TicketAdviceHandler"}


def _readers() -> list[tuple[type, str]]:
    return sorted(
        (
            (cls, name)
            for cls in _HANDLERS
            for name, member in vars(cls).items()
            if inspect.iscoroutinefunction(member)
            and name not in _ENTRY_POINTS
            and not name.startswith("__")
        ),
        key=lambda pair: (pair[0].__name__, pair[1]),
    )


def test_the_reader_roster_is_not_empty() -> None:
    """A parametrised gate over an empty roster is a green test that checks nothing."""
    found = [f"{cls.__name__}.{name}" for cls, name in _readers()]
    assert len(found) >= 4, f"introspection found almost no readers: {found}"


#: Supplied BY PARAMETER NAME. An unknown name fails rather than being guessed: a new
#: reader with a new parameter must be added here deliberately, because a gate that
#: invents a value is a gate that stops testing what it names.
_ARGUMENTS: dict[str, Any] = {
    "project_id": "pid",
    "external_id": "10583",
    # Non-empty on purpose: a reader handed nothing has nothing to read, would return
    # healthy, and the case would pass without ever reaching the peer.
    "files": ["dwh/cardgate.py"],
    "entity_fqns": ["pid::file/dwh/cardgate.py"],
}


def _call_arguments(func: Any, stub: Any) -> dict[str, Any]:  # noqa: ANN401
    args: dict[str, Any] = {}
    for name in inspect.signature(func).parameters:
        if name == "self":
            continue
        if name == "graph":
            args[name] = stub
            continue
        assert name in _ARGUMENTS, (
            f"reader parameter '{name}' has no value in this gate — add one deliberately "
            f"rather than letting the case be skipped"
        )
        args[name] = _ARGUMENTS[name]
    return args


def _has_marker(value: Any) -> bool:  # noqa: ANN401
    """Did this reader declare a failure, in whatever shape it carries one?"""
    degraded = getattr(value, "degraded", None)
    if degraded:
        return True
    return bool(isinstance(value, dict) and value.get("degraded"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cls", "name"),
    _readers(),
    ids=[f"{cls.__name__}.{name}" for cls, name in _readers()],
)
async def test_a_dead_peer_produces_a_marker(cls: type, name: str) -> None:
    handler = cls()
    func = getattr(handler, name)
    result = await func(**_call_arguments(func, _BoomStub()))
    assert _has_marker(result), (
        f"{cls.__name__}.{name} swallowed an outage: it returned {result!r} with no "
        f"degradation marker, so 'could not read' is indistinguishable from 'nothing here'"
    )


@pytest.mark.asyncio
async def test_a_healthy_peer_produces_no_marker() -> None:
    """The control case for the whole class.

    Without it every assertion above would also pass on a reader that reported a marker
    unconditionally, which is the opposite defect and just as wrong.
    """

    class _Fine:
        async def resolve_tickets(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            class _Resp:
                json_payload = '{"tickets": []}'
            return _Resp()

        async def get_ticket_code_links(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            class _Resp:
                json_payload = '{"code": [], "tickets": []}'
            return _Resp()

        async def get_context_for_path(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            class _Resp:
                json_payload = '{"conventions": [], "smells": []}'
            return _Resp()

    handler = TicketAdviceHandler()
    stub = _Fine()
    for cls, name in _readers():
        func = getattr(cls(), name) if cls is not TicketAdviceHandler else getattr(
            handler, name,
        )
        result = await func(**_call_arguments(func, stub))
        assert not _has_marker(result), f"{cls.__name__}.{name} cried outage on a live peer"
