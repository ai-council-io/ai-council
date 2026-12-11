"""A failed read must not be served as an empty fact (AM-1.6.b-1).

Every fetch behind `brief_me_on` and `check_conventions_before_editing` is
deliberately non-fatal — one unreachable section must not fail the whole answer.
The price of that resilience was invisible: `except Exception: return []` made
"the conventions could not be read" indistinguishable from "no conventions apply
to this file".

That is the exact inverse of this project's own default convention, which tells
agents an empty result is a fact and must never be filled in from memory. The
rule only holds if the system does not hand out failures dressed as facts.

ADR-054 already solved the same problem on the write path: when the diagram
validator is unreachable the body is stored anyway and stamped `unvalidated`, so
nothing is lost and nobody mistakes it for validated. These tests hold the read
path to the same standard.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from rag_service import enforcement

if TYPE_CHECKING:
    from ai_council_proto.ai_council.graph.v1 import GraphServiceStub


def _as_stub(fake: object) -> GraphServiceStub:
    """Present the fake as the stub the handler declares.

    Same reason as the sibling convention tests: the fake implements exactly the
    RPCs used (by failing them, which is the point), so it fits structurally
    while the annotation is nominal.
    """
    return cast("GraphServiceStub", fake)


def _degraded_kinds(result: dict[str, Any]) -> list[str]:
    return [d["kind"] for d in result.get("degraded", [])]


class _BoomStub:
    """A graph-service whose every RPC fails the way a real outage does."""

    def __init__(self, message: str = "connection refused") -> None:
        self.message = message

    def __getattr__(self, _name: str) -> Any:  # noqa: ANN401
        async def _fail(*_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
            raise ConnectionError(self.message)

        return _fail


@pytest.mark.asyncio
async def test_unreadable_conventions_are_declared_not_silently_empty() -> None:
    """The headline case: brief_me_on's rulebook section.

    `brief_me_on` is the tool the KB-first gate forces an agent to call before
    reading code, so an empty conventions section here is read as "this module
    has no rules" and acted on.
    """
    handler = enforcement.BriefingHandler()

    result = await handler._fetch_conventions(_as_stub(_BoomStub()), "proj", "file/repo/x.py")  # noqa: SLF001

    assert result.entries == [], "a failed fetch must not invent entries"
    assert result.degraded is not None, (
        "the failure was swallowed: the caller cannot tell an empty rulebook "
        "from an unreadable one"
    )
    assert result.degraded["kind"] == "conventions"
    assert result.degraded["target"] == "file/repo/x.py"
    assert "connection refused" in result.degraded["detail"]


@pytest.mark.asyncio
async def test_the_detail_carries_a_message_not_a_stack_trace() -> None:
    """It reaches an agent's context and a UI, so it stays short and clean."""
    handler = enforcement.BriefingHandler()

    result = await handler._fetch_conventions(_as_stub(_BoomStub("boom")), "proj", "x")  # noqa: SLF001

    detail = result.degraded["detail"] if result.degraded else ""
    assert "Traceback" not in detail
    assert "\n" not in detail, f"multi-line detail leaks a trace: {detail!r}"
    assert len(detail) < 300


@pytest.mark.asyncio
async def test_check_conventions_declares_an_unreadable_project_rulebook() -> None:
    """Project-scope rules reach every file, so losing them silently is worse.

    They are the channel the default conventions ride on — the ones that must
    arrive before the agent writes anything.
    """
    handler = enforcement.ConventionCheckHandler()

    result = await handler._fetch_project_conventions(_as_stub(_BoomStub()), "proj")  # noqa: SLF001

    assert result.entries == []
    assert result.degraded is not None, "an unreadable project rulebook was reported as empty"
    assert result.degraded["kind"] == "project_conventions"


@pytest.mark.asyncio
async def test_a_healthy_fetch_declares_nothing() -> None:
    """The flag must stay rare, or it becomes noise and gets ignored."""
    stub = MagicMock()
    # A bare JSON list, which is what graph-service's GetProjectConventions actually
    # sends (`domain/conventions.py::get_project_conventions` returns a list, and the
    # servicer json-dumps it). The fixture used to say `{"conventions": []}`; that shape
    # never reaches this code, and the test only passed because the parser swallowed a
    # payload it could not read and answered "no conventions" — the very defect this
    # file exists to prevent, sitting inside its own fixture.
    stub.get_project_conventions = AsyncMock(
        return_value=MagicMock(json_payload="[]"),
    )
    handler = enforcement.ConventionCheckHandler()

    result = await handler._fetch_project_conventions(stub, "proj")  # noqa: SLF001

    assert result.degraded is None, (
        "a successful fetch that legitimately found nothing was marked degraded; "
        "an empty rulebook IS a fact and must read as one"
    )
    assert result.entries == []
