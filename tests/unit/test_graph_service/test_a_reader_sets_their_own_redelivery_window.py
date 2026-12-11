"""The redelivery window can be the READER's, not only the installation's — and it is applied to
what the reader says it holds.

A person's context-delivery settings (ADR-149) carry ``knowledge_redelivery_minutes``; the hook
sends it as ``redelivery_window_minutes`` and the gateway forwards it on
``ConventionsForPathRequest``. The field is ``optional`` because absence and zero are different
answers: ABSENT is the installation's window (``AI_COUNCIL_KNOWLEDGE_REDELIVERY_WINDOW_MINUTES``,
what every caller predating the field gets), while 0 is a real choice — never withhold, deliver in
full on every touch. A plain int32 cannot tell them apart.

Since KC-0.1 the window is applied to ``held`` — the entries the hook showed the reader whole, with
their age — and graph-service asks nobody else. These tests drive the real servicer with the
context domain replaced, and read which keys reach it.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import ConventionsForPathRequest, HeldKnowledge
from ai_council_shared.knowledge_redelivery import REDELIVERY_WINDOW_MAX_MINUTES, delivery_key
from graph_service.config import settings
from graph_service.domain import context as context_domain
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status

#: Distinct from every value the tests send, so "the installation's window was used" cannot be
#: confused with a reader who happened to ask for the same number.
INSTALLATION_WINDOW = 37

_PID = "3f2a91c4-5b7e-4d18-9a02-6c1e8f4b3d7a"
#: Shown 30 minutes ago: inside the installation's window and a 60-minute one.
_YOUNG = delivery_key(f"{_PID}::knowledge/note/{'a' * 32}", "v")
#: Shown 45 minutes ago: past the installation's window, inside a 60-minute one.
_OLD = delivery_key(f"{_PID}::knowledge/note/{'b' * 32}", "v")
_HELD = [HeldKnowledge(key=_YOUNG, age_minutes=30), HeldKnowledge(key=_OLD, age_minutes=45)]


async def _ask(
    monkeypatch: pytest.MonkeyPatch, request: ConventionsForPathRequest,
) -> list[Any]:
    """The `held` keys the servicer handed the context domain, one list entry per call."""
    asked: list[Any] = []

    async def _context(*_a: object, **kwargs: Any) -> dict[str, Any]:  # noqa: ANN401
        asked.append(kwargs.get("held"))
        return {}

    async def _reader(**_k: object) -> tuple[object, object, object]:
        return (), [], {}

    monkeypatch.setattr(context_domain, "get_context_for_path", _context)
    monkeypatch.setattr(
        settings, "knowledge_redelivery_window_minutes", INSTALLATION_WINDOW,
    )
    impl = GraphServiceImpl(repository=MagicMock())
    monkeypatch.setattr(impl, "_delivery_reader", _reader)
    await impl.get_context_for_path(request)
    return asked


def _request(window: int | None = None, held: list[HeldKnowledge] | None = None) -> ConventionsForPathRequest:
    return ConventionsForPathRequest(
        project_id="p", file_path="a.py", redelivery_window_minutes=window,
        held=_HELD if held is None else held,
    )


@pytest.mark.asyncio
async def test_the_window_the_reader_names_is_the_window_applied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = await _ask(monkeypatch, _request(60))

    assert asked == [frozenset({_YOUNG, _OLD})], (
        "the reader's window arrived on the wire and the installation's was applied instead"
    )


@pytest.mark.asyncio
async def test_zero_is_a_window_not_an_absence(monkeypatch: pytest.MonkeyPatch) -> None:
    """0 = never withhold. Read as "not sent", it would silently restore the installation's window."""
    asked = await _ask(monkeypatch, _request(0))

    assert asked == [frozenset()]


@pytest.mark.asyncio
async def test_a_reader_who_names_no_window_gets_the_installation_s(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control, and every caller that predates the field."""
    asked = await _ask(monkeypatch, _request())

    assert asked == [frozenset({_YOUNG})]


@pytest.mark.asyncio
async def test_a_reader_who_holds_nothing_is_withheld_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hook that predates `held`, or a reader that was shown nothing whole yet."""
    asked = await _ask(monkeypatch, _request(60, held=[]))

    assert asked == [frozenset()]


@pytest.mark.parametrize("window", [-1, REDELIVERY_WINDOW_MAX_MINUTES + 1])
@pytest.mark.asyncio
async def test_a_window_outside_the_bounds_is_refused(
    monkeypatch: pytest.MonkeyPatch, window: int,
) -> None:
    """Refused by name rather than clamped: a clamp would hand a caller a window it did not ask for."""
    with pytest.raises(GRPCError) as refused:
        await _ask(monkeypatch, _request(window))

    assert refused.value.status == Status.INVALID_ARGUMENT
    assert "redelivery_window_minutes" in str(refused.value.message)


@pytest.mark.parametrize("window", [0, 60])
def test_the_window_survives_the_wire(window: int) -> None:
    """What the gateway serialises is what graph-service parses — zero included."""
    parsed = ConventionsForPathRequest().parse(bytes(_request(window)))

    assert parsed.redelivery_window_minutes == window


def test_an_absent_window_stays_absent_across_the_wire() -> None:
    parsed = ConventionsForPathRequest().parse(bytes(_request()))

    assert parsed.redelivery_window_minutes is None, (
        "an unset window came back as a value: every caller predating the field would be read "
        "as asking for that window instead of the installation's"
    )


def test_what_the_reader_holds_survives_the_wire() -> None:
    parsed = ConventionsForPathRequest().parse(bytes(_request(60)))

    assert [(h.key, h.age_minutes) for h in parsed.held] == [(_YOUNG, 30), (_OLD, 45)]
