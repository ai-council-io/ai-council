"""Reusable MCP / gRPC tool-call instrumentation middleware.

Design contract — fire-and-forget:

- :func:`instrument_tool` wraps an async callable. On invocation it records a
  Prometheus counter + histogram sample, builds an :class:`McpToolCallEvent`
  proto message describing the call, and hands the message off to a
  :class:`DispatcherProtocol` implementation for async batch delivery.
- The middleware **never raises** from telemetry failures. If the dispatcher
  is full, misconfigured, or explodes, the wrapper logs at WARNING and returns
  the real tool result unchanged (or re-raises the tool's own exception).
- Bounded queue guarantees live in the dispatcher implementation; the
  middleware simply calls :meth:`DispatcherProtocol.enqueue` which must be
  non-blocking and constant-time.

Per ``knowledge/note/7bae757dc99a4e1a9748667fbc531235`` Phase 0.C, the middleware is placed in
``packages/shared`` because other services (rag-service sync calls, future
api-gateway endpoints) can reuse the same instrumentation pattern.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from prometheus_client import Counter, Gauge, Histogram

from ai_council_shared.mcp_config import SESSION_ID_HEADER
from ai_council_shared.metrics import mcp_calls_unattributed_total
from ai_council_shared.telemetry.identifiers import (
    safe_identifiers_from_rendered,
)
from ai_council_shared.telemetry.token_estimators import (
    CharCountEstimator,
    TokenEstimator,
)

if TYPE_CHECKING:
    from ai_council_proto.ai_council.telemetry.v1 import McpToolCallEvent

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Prometheus metrics (module-level singletons)
# ---------------------------------------------------------------------------

MCP_TOOL_CALLS_TOTAL = Counter(
    "ai_council_mcp_tool_calls_total",
    "Total MCP tool invocations, labelled by outcome.",
    labelnames=("tool_name", "project", "client", "success"),
)

MCP_TOOL_DURATION_SECONDS = Histogram(
    "ai_council_mcp_tool_duration_seconds",
    "Wall-clock duration of MCP tool invocations.",
    labelnames=("tool_name",),
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

MCP_TOOL_TOKENS_TOTAL = Counter(
    "ai_council_mcp_tool_tokens_total",
    "Estimated tokens consumed by MCP tool invocations.",
    labelnames=("tool_name", "direction", "estimator"),
)

MCP_DISPATCHER_EVENTS_DROPPED_TOTAL = Counter(
    "ai_council_mcp_dispatcher_events_dropped_total",
    "Telemetry events dropped by the dispatcher.",
    labelnames=("reason",),
)

MCP_SESSION_CALLS = Histogram(
    "ai_council_mcp_session_calls",
    "Number of MCP tool calls per agent session (sampled at session end/heartbeat).",
    labelnames=("client",),
    buckets=(1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500),
)

MCP_PROFILE_ACTIVE = Gauge(
    "ai_council_mcp_profile_active",
    "Currently active MCP tool profile (1 = active, 0 = inactive).",
    labelnames=("profile",),
)


# ---------------------------------------------------------------------------
# Context + extractor protocols
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class TelemetryContext:
    """Per-call telemetry context.

    Populated by a context provider (mcp-server-specific) and passed to
    :func:`instrument_tool` so the middleware does not need to know how
    sessions and users are resolved.
    """

    session_id: str
    user_id: str | None
    user_name: str | None
    client_name: str
    client_version: str
    project_id: str = ""
    # ADR-041 phase 7.4: tenant the process's token is bound to. Stamped onto every
    # emitted event so the read path (MCP Live) can scope by company. Empty for
    # legacy/untenanted tokens.
    company_id: str = ""
    active_feature_flags: dict[str, str] = field(default_factory=dict)
    mcp_profile: str | None = None
    active_modes: list[str] = field(default_factory=list)
    # Who named this call's session (``X-AI-Council-Session-Source``: hook / hook-unverified /
    # none / spawner, or ``absent`` when no bridge sent the header) — what tells "re-install the
    # bridge" from "the marker is missing" for an unattributed call. Empty: the producer predates
    # the field.
    session_source: str = ""
    # The kind of run the spawner declared (``X-AI-Council-Run-Kind``), as declared: the closed
    # set (``ai_council_shared.mcp_config.RUN_KINDS``) is applied where the value is stored.
    # Empty: the client declared nothing.
    run_kind: str = ""


@runtime_checkable
class ToolArgsFingerprintExtractor(Protocol):
    """Extract a PII-safe dict of categorical / length fields from tool args."""

    def extract(self, args: dict[str, object]) -> dict[str, str]:
        ...


@runtime_checkable
class DispatcherProtocol(Protocol):
    """Minimal contract the middleware needs from a telemetry dispatcher."""

    def enqueue(self, event: object) -> None:
        ...


class ToolRegistry:
    """Registry of per-tool fingerprint extractors.

    Unlike a dict with a default extractor, unregistered lookups raise
    ``KeyError`` so the automated PII gate test (see
    ``tests/unit/test_mcp_server/test_pii_gate.py``) can detect tools that
    someone forgot to whitelist.
    """

    def __init__(self) -> None:
        self._extractors: dict[str, ToolArgsFingerprintExtractor] = {}

    def register(self, tool_name: str, extractor: ToolArgsFingerprintExtractor) -> None:
        self._extractors[tool_name] = extractor

    def get(self, tool_name: str) -> ToolArgsFingerprintExtractor:
        if tool_name not in self._extractors:
            raise KeyError(
                f"no fingerprint extractor registered for tool '{tool_name}' — "
                "register one in services/mcp-server/.../telemetry/fingerprints.py",
            )
        return self._extractors[tool_name]

    def tool_names(self) -> list[str]:
        return list(self._extractors.keys())

    def __contains__(self, tool_name: object) -> bool:
        return isinstance(tool_name, str) and tool_name in self._extractors


# ---------------------------------------------------------------------------
# Hashing helpers
# ---------------------------------------------------------------------------


def _hash_args(args: dict[str, object]) -> str:
    """Return a deterministic short blake2b hash of the serialized args.

    Uses a sorted JSON dump so the same args dict always hashes the same way.
    Values that can't be JSON-serialized are converted via ``str``.
    """
    try:
        payload = json.dumps(args, sort_keys=True, default=str)
    except Exception:
        # Very defensive fallback.
        payload = str(sorted((str(k), str(v)) for k, v in args.items()))
    return hashlib.blake2b(payload.encode("utf-8"), digest_size=8).hexdigest()


def _response_size(result: object) -> int:
    if result is None:
        return 0
    if isinstance(result, (bytes, bytearray)):
        return len(result)
    if isinstance(result, str):
        return len(result.encode("utf-8"))
    try:
        return len(str(result).encode("utf-8"))
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# Result-side fingerprint (AM-2.1)
# ---------------------------------------------------------------------------

#: A count, a length — anything numeric.
_SAFE_NUMBER = re.compile(r"^-?\d{1,19}$")
#: A short lowercase token: an enum, a category, a boolean. Hyphens allowed for
#: values like ``claude-code``.
_SAFE_ENUM = re.compile(r"^[a-z][a-z_-]{0,31}$")

#: Values longer than this are never tokens, whatever they match.
_MAX_RESULT_VALUE_LEN = 32


def _coerce_result_value(value: object) -> str:
    """Normalise before judging, so ``True`` becomes a safe token rather than junk."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def sanitise_result_fingerprint(raw: Mapping[str, object]) -> dict[str, str]:
    """Keep only count-, boolean- and enum-shaped values; drop the rest.

    This is a structural filter, not a blocklist of known-bad strings, and the
    difference matters. A response holds knowledge bodies, file content and code,
    so the tempting extractor — "just take the first 80 characters so I can see
    what came back" — leaks on its first call while passing every type check. A
    list of forbidden markers cannot catch that: it only knows the strings someone
    thought to add. Accepting only shapes that CANNOT carry prose does.

    A dropped value is reported as ``_dropped`` rather than silently removed: an
    extractor whose output disappears is a bug someone needs to see, and a silent
    filter would hide it for as long as nobody compares expectations to the table.
    """
    clean: dict[str, str] = {}
    dropped = 0
    for key, value in raw.items():
        text = _coerce_result_value(value)
        if (
            len(text) <= _MAX_RESULT_VALUE_LEN
            and (_SAFE_NUMBER.match(text) or _SAFE_ENUM.match(text))
            and _SAFE_ENUM.match(str(key)) is not None
        ):
            clean[str(key)] = text
        else:
            dropped += 1
    if dropped:
        clean["_dropped"] = str(dropped)
    return clean


def _build_event(
    *,
    tool_name: str,
    ctx: TelemetryContext,
    started_at: float,
    duration_ms: int,
    success: bool,
    error_type: str,
    request_size_bytes: int,
    response_size_bytes: int,
    input_tokens: int,
    output_tokens: int,
    args_hash: str,
    fingerprint: dict[str, str],
    result_fingerprint: dict[str, str] | None = None,
    delivered_knowledge: list[str] | None = None,
) -> object:
    """Construct a ``McpToolCallEvent`` proto message.

    Imported lazily so callers of this module that don't actually invoke
    instrumentation (e.g. unit tests that mock everything) don't pay the
    import cost for the generated proto stubs.
    """
    from ai_council_proto.ai_council.common.v1 import Timestamp  # noqa: PLC0415
    from ai_council_proto.ai_council.telemetry.v1 import (  # noqa: PLC0415
        McpToolCallEvent,
    )

    seconds = int(started_at)
    nanos = int((started_at - seconds) * 1_000_000_000)
    event = McpToolCallEvent(
        tool_name=tool_name,
        started_at=Timestamp(seconds=seconds, nanos=nanos),
        duration_ms=duration_ms,
        success=success,
        error_type=error_type,
        request_size_bytes=request_size_bytes,
        response_size_bytes=response_size_bytes,
        estimated_input_tokens=input_tokens,
        estimated_output_tokens=output_tokens,
        args_hash=args_hash,
        args_fingerprint=dict(fingerprint),
        result_fingerprint=dict(result_fingerprint or {}),
        delivered_knowledge=list(delivered_knowledge or []),
    )
    _stamp_caller(event, ctx)
    return event


def _stamp_caller(event: McpToolCallEvent, ctx: TelemetryContext) -> None:
    """Write onto ``event`` who made the call: everything the context knows about the caller."""
    event.session_id = ctx.session_id
    event.project_id = ctx.project_id or ""
    event.user_id = ctx.user_id or ""
    event.company_id = ctx.company_id or ""
    event.client_name = ctx.client_name
    event.client_version = ctx.client_version
    event.feature_flags = dict(ctx.active_feature_flags)
    event.mcp_profile = ctx.mcp_profile or ""
    event.active_modes = list(ctx.active_modes)
    event.session_source = ctx.session_source
    event.run_kind = ctx.run_kind


# ---------------------------------------------------------------------------
# instrument_tool — the factory used by mcp-server wrap.py
# ---------------------------------------------------------------------------

AsyncToolFn = Callable[..., Awaitable[Any]]

#: Takes the value the tool returned, gives back PII-safe measurements of it.
#: Whatever it returns passes through :func:`sanitise_result_fingerprint`, so a
#: careless extractor is contained rather than trusted.
ResultFingerprintExtractor = Callable[[Any], Mapping[str, object]]
ContextProvider = Callable[[], TelemetryContext]


def instrument_tool(
    tool_name: str,
    inner: AsyncToolFn,
    *,
    extractor: ToolArgsFingerprintExtractor,
    context_provider: ContextProvider,
    dispatcher: DispatcherProtocol,
    token_estimator: TokenEstimator | None = None,
    result_extractor: ResultFingerprintExtractor | None = None,
) -> AsyncToolFn:
    """Wrap ``inner`` with Prometheus metrics + event dispatch.

    The wrapper preserves ``inner``'s return value and exception behaviour.
    Telemetry failures (context lookup, dispatcher full, proto build error)
    are swallowed and logged at WARNING — callers must not observe a new
    exception class because of instrumentation.
    """
    estimator: TokenEstimator = token_estimator or CharCountEstimator()

    async def wrapper(**kwargs: Any) -> Any:  # noqa: ANN401 — passthrough wrapper
        started_at = time.time()
        perf_start = time.perf_counter()
        args_hash = _hash_args(kwargs)

        try:
            fingerprint = dict(extractor.extract(kwargs))
        except Exception:  # pragma: no cover — extractor bug path
            logger.warning(
                "fingerprint extractor failed for tool %s", tool_name, exc_info=True,
            )
            fingerprint = {}

        # Request token estimate is based on the raw kwargs JSON so we have
        # something meaningful without exposing their content downstream.
        try:
            request_blob = json.dumps(kwargs, default=str, ensure_ascii=False)
        except Exception:
            request_blob = str(kwargs)
        request_size_bytes = len(request_blob.encode("utf-8"))
        input_tokens = estimator.estimate(request_blob)

        error_type = ""
        result: Any = None
        try:
            result = await inner(**kwargs)
        except Exception as exc:
            error_type = type(exc).__name__
            duration_ms = int((time.perf_counter() - perf_start) * 1000)
            try:
                _err_ctx = context_provider()
                _err_project = _err_ctx.project_id
                _err_client = _err_ctx.client_name or "unknown"
            except Exception:
                _err_project = ""
                _err_client = "unknown"
            _emit_metrics(
                tool_name=tool_name,
                project_id=_err_project,
                client_name=_err_client,
                success=False,
                duration_ms=duration_ms,
                input_tokens=input_tokens,
                output_tokens=0,
                estimator_name=estimator.name,
            )
            _try_dispatch(
                dispatcher=dispatcher,
                context_provider=context_provider,
                tool_name=tool_name,
                started_at=started_at,
                duration_ms=duration_ms,
                success=False,
                error_type=error_type,
                request_size_bytes=request_size_bytes,
                response_size_bytes=0,
                input_tokens=input_tokens,
                output_tokens=0,
                args_hash=args_hash,
                fingerprint=fingerprint,
            )
            raise

        duration_ms = int((time.perf_counter() - perf_start) * 1000)
        response_size_bytes = _response_size(result)

        # Only on the success path: there is no result to fingerprint when the
        # call raised, and handing the extractor a None would invite it to report
        # "0 entries" for a failure — a fabricated fact, not a measurement.
        # Harvested from the answer itself, and made safe before it goes anywhere:
        # a code-entity FQN or a branch name is dropped rather than hashed, and a
        # knowledge FQN keeps only its project, its type and a digest of its tail
        # (AM-2.2). Unconditional, because identity is not a per-tool refinement —
        # any tool that hands an entry over should record that it did.
        delivered_knowledge = safe_identifiers_from_rendered(result)

        result_fingerprint: dict[str, str] = {}
        if result_extractor is not None:
            try:
                result_fingerprint = sanitise_result_fingerprint(result_extractor(result))
            except Exception:
                logger.warning(
                    "result fingerprint extractor failed for tool %s",
                    tool_name, exc_info=True,
                )
                result_fingerprint = {}
        output_text = result if isinstance(result, str) else (
            str(result) if result is not None else ""
        )
        output_tokens = estimator.estimate(output_text)

        ctx_snapshot_client = "unknown"
        ctx_snapshot_project = ""
        try:
            snapshot = context_provider()
            ctx_snapshot_client = snapshot.client_name or "unknown"
            ctx_snapshot_project = snapshot.project_id or ""
        except Exception:
            pass

        _emit_metrics(
            tool_name=tool_name,
            project_id=ctx_snapshot_project,
            client_name=ctx_snapshot_client,
            success=True,
            duration_ms=duration_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimator_name=estimator.name,
        )
        _try_dispatch(
            dispatcher=dispatcher,
            context_provider=context_provider,
            tool_name=tool_name,
            started_at=started_at,
            duration_ms=duration_ms,
            success=True,
            error_type="",
            request_size_bytes=request_size_bytes,
            response_size_bytes=response_size_bytes,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            args_hash=args_hash,
            fingerprint=fingerprint,
            result_fingerprint=result_fingerprint,
            delivered_knowledge=delivered_knowledge,
        )
        return result

    wrapper.__wrapped_tool_name__ = tool_name  # type: ignore[attr-defined]
    return wrapper


def _emit_metrics(
    *,
    tool_name: str,
    project_id: str,
    client_name: str,
    success: bool,
    duration_ms: int,
    input_tokens: int,
    output_tokens: int,
    estimator_name: str,
) -> None:
    try:
        MCP_TOOL_CALLS_TOTAL.labels(
            tool_name=tool_name,
            project=project_id or "unknown",
            client=client_name or "unknown",
            success="true" if success else "false",
        ).inc()
        MCP_TOOL_DURATION_SECONDS.labels(tool_name=tool_name).observe(duration_ms / 1000.0)
        if input_tokens:
            MCP_TOOL_TOKENS_TOTAL.labels(
                tool_name=tool_name,
                direction="input",
                estimator=estimator_name,
            ).inc(input_tokens)
        if output_tokens:
            MCP_TOOL_TOKENS_TOTAL.labels(
                tool_name=tool_name,
                direction="output",
                estimator=estimator_name,
            ).inc(output_tokens)
    except Exception:  # pragma: no cover
        logger.warning("failed to emit Prometheus metrics for %s", tool_name, exc_info=True)


def _try_dispatch(
    *,
    dispatcher: DispatcherProtocol,
    context_provider: ContextProvider,
    tool_name: str,
    started_at: float,
    duration_ms: int,
    success: bool,
    error_type: str,
    request_size_bytes: int,
    response_size_bytes: int,
    input_tokens: int,
    output_tokens: int,
    args_hash: str,
    fingerprint: dict[str, str],
    result_fingerprint: dict[str, str] | None = None,
    delivered_knowledge: list[str] | None = None,
) -> None:
    try:
        ctx = context_provider()
    except Exception:
        logger.warning(
            "context provider failed for %s, skipping telemetry event", tool_name, exc_info=True,
        )
        return
    if not ctx.session_id:
        # Declared degradation. The call is still recorded — tool statistics do
        # not depend on knowing the session — but "nobody named this run" is a
        # fact, and one the operator has to be able to see. It went unsaid for a
        # week in August 2026 while the sessions page filled with work nobody
        # did (the transport dropped sessions in protocol 2026-07-28, so
        # attribution now rests entirely on the spawner setting the header).
        logger.warning(
            "MCP call %s carries no session id — recorded unattributed. The "
            "spawner must set %s (see ai_council_shared.mcp_config).",
            tool_name, SESSION_ID_HEADER,
        )
        mcp_calls_unattributed_total.labels(tool=tool_name).inc()
    try:
        event = _build_event(
            tool_name=tool_name,
            ctx=ctx,
            started_at=started_at,
            duration_ms=duration_ms,
            success=success,
            error_type=error_type,
            request_size_bytes=request_size_bytes,
            response_size_bytes=response_size_bytes,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            args_hash=args_hash,
            fingerprint=fingerprint,
            result_fingerprint=result_fingerprint,
            delivered_knowledge=delivered_knowledge,
        )
    except Exception:
        logger.warning("failed to build telemetry event for %s", tool_name, exc_info=True)
        return
    try:
        dispatcher.enqueue(event)
    except Exception:
        logger.warning("dispatcher.enqueue raised for %s", tool_name, exc_info=True)


__all__ = [
    "MCP_DISPATCHER_EVENTS_DROPPED_TOTAL",
    "MCP_SESSION_CALLS",
    "MCP_TOOL_CALLS_TOTAL",
    "MCP_TOOL_DURATION_SECONDS",
    "MCP_TOOL_TOKENS_TOTAL",
    "DispatcherProtocol",
    "TelemetryContext",
    "ToolArgsFingerprintExtractor",
    "ToolRegistry",
    "instrument_tool",
]
