"""A PII-safe fingerprint of what a tool DELIVERED, not only what it was asked (AM-2.1.a).

Today's telemetry records the request: which tool, how heavy, what shape of
arguments. It says nothing about the answer, so nothing downstream can tell a
call that returned the thing the agent needed from a call that returned nothing.
That gap is what blocks the knowledge lifecycle (S1), the response-budget work
(S3) and the curator signal (S4) — all three need to know what came back.

`instrument_tool` already holds the answer: it awaits `inner(**kwargs)` and keeps
the value to size it. So this is not a new layer, it is a second extractor at a
point that already exists.

## Rules these tests hold

* **Instrumentation never changes what the caller sees.** A broken result
  extractor must not turn a working tool into a failing one — the existing arg
  extractor is already guarded that way and the new one gets the same treatment.
* **Only PII-safe values.** The same corpus of markers the arg gate uses, applied
  to the result side. A response is MORE dangerous than a request here: it
  contains file content, knowledge bodies and code.
* **Counts, not identifiers, in this block.** AM-2.2 decides the identifier rule
  (a knowledge FQN carries no path or branch and may be written as-is; an entity
  FQN embeds a path and may only be hashed). Emitting identifiers before that
  decision would build the leak that block exists to prevent.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_shared.telemetry.mcp_middleware import TelemetryContext, instrument_tool

PII_MARKERS = (
    "SECRET_TOKEN_abc123",
    "/etc/passwd",
    "-----BEGIN PRIVATE KEY-----",
    "feat/ACME-4412-customer-migration",
)


class _Recorder:
    """Captures the events instrumentation would dispatch."""

    def __init__(self) -> None:
        self.events: list[Any] = []

    def enqueue(self, event: Any) -> None:  # noqa: ANN401 — proto passthrough
        self.events.append(event)


class _ArgsExtractor:
    """Minimal stand-in for the real arg extractor protocol."""

    def extract(self, args: dict[str, object]) -> dict[str, str]:
        return {"args_count": str(len(args))}


def _context() -> TelemetryContext:
    return TelemetryContext(
        session_id="s-1", project_id="p-1", user_id="u-1", user_name=None,
        client_name="claude-code", client_version="1",
    )


def _instrument(inner: Any, *, result_extractor: Any = None) -> tuple[Any, _Recorder]:  # noqa: ANN401
    recorder = _Recorder()
    fn = instrument_tool(
        "probe_tool",
        inner,
        extractor=_ArgsExtractor(),
        context_provider=lambda: _context(),
        dispatcher=recorder,
        result_extractor=result_extractor,
    )
    return fn, recorder


@pytest.mark.asyncio
async def test_the_result_fingerprint_reaches_the_event() -> None:
    async def inner(**_kw: Any) -> str:
        return "<brief>…</brief>"

    fn, recorder = _instrument(
        inner, result_extractor=lambda result: {"entries": "3", "empty": "false"},
    )

    assert await fn(target="x") == "<brief>…</brief>", "the caller's value changed"
    assert recorder.events, "no event dispatched"
    assert dict(recorder.events[0].result_fingerprint) == {"entries": "3", "empty": "false"}


@pytest.mark.asyncio
async def test_a_tool_without_a_result_extractor_still_works() -> None:
    """Coverage arrives tool by tool, so the absence must be ordinary."""
    async def inner(**_kw: Any) -> str:
        return "ok"

    fn, recorder = _instrument(inner)

    assert await fn() == "ok"
    assert dict(recorder.events[0].result_fingerprint) == {}


@pytest.mark.asyncio
async def test_a_broken_result_extractor_does_not_break_the_tool() -> None:
    """The rule instrumentation already follows for arguments.

    A telemetry bug that turns a working tool into a failing one is worse than no
    telemetry, and the failure would be attributed to the tool.
    """
    def boom(_result: Any) -> dict[str, str]:  # noqa: ANN401
        msg = "extractor is broken"
        raise RuntimeError(msg)

    async def inner(**_kw: Any) -> str:
        return "the real answer"

    fn, recorder = _instrument(inner, result_extractor=boom)

    assert await fn() == "the real answer"
    assert recorder.events, "the event was dropped along with the extractor failure"
    assert dict(recorder.events[0].result_fingerprint) == {}


@pytest.mark.asyncio
async def test_a_failed_tool_call_reports_no_result_fingerprint() -> None:
    """There is no result to fingerprint, and inventing one would be a lie."""
    async def inner(**_kw: Any) -> str:
        msg = "downstream is down"
        raise ConnectionError(msg)

    calls: list[Any] = []

    def spy(result: Any) -> dict[str, str]:  # noqa: ANN401
        calls.append(result)
        return {"entries": "0"}

    fn, recorder = _instrument(inner, result_extractor=spy)

    with pytest.raises(ConnectionError):
        await fn()

    assert not calls, "the extractor was handed the absence of a result"
    assert recorder.events
    assert dict(recorder.events[0].result_fingerprint) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", PII_MARKERS)
async def test_a_result_fingerprint_never_echoes_content(marker: str) -> None:
    """The gate, at the mechanism level.

    A response carries more dangerous material than a request — knowledge bodies,
    file content, code. An extractor that measured the answer by slicing it would
    pass every type check and leak on the first call.
    """
    async def inner(**_kw: Any) -> str:
        return f"<brief>{marker} and more</brief>"

    # A deliberately naive extractor: the shape a well-meaning author reaches for.
    fn, recorder = _instrument(inner, result_extractor=lambda r: {"head": str(r)[:80]})

    await fn()
    leaked = dict(recorder.events[0].result_fingerprint)
    assert marker not in " ".join(leaked.values()), (
        f"the result fingerprint echoed {marker!r}: {leaked}"
    )


@pytest.mark.asyncio
async def test_values_are_coerced_to_strings_like_the_args_side() -> None:
    """The proto field is map<string, string>; an int would fail at build time."""
    async def inner(**_kw: Any) -> str:
        return "x"

    fn, recorder = _instrument(inner, result_extractor=lambda _r: {"entries": 3, "empty": False})

    await fn()
    assert dict(recorder.events[0].result_fingerprint) == {"entries": "3", "empty": "false"}
