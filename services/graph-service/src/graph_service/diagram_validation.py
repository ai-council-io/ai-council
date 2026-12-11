"""Write-time validation of knowledge bodies against the real mermaid (ADR-054).

Graph-service owns the knowledge domain, so the rule "a stored body renders"
is enforced here — at the storage boundary — and not in api-gateway, which any
direct-gRPC writer would bypass.

The verdict comes from ``diagram-validator``, a Node sidecar running the same
mermaid the UI renders with. A validator written in Python would be a second,
subtly different grammar, and it would eventually lie.

Design principles:

* **Pluggable.** :class:`DiagramValidator` is injected; tests and any
  deployment without the sidecar get :class:`NullDiagramValidator`.
* **A rejection is not a failure.** The sidecar answers 200 with
  ``valid: false`` for a bad diagram; only transport faults and 5xx are
  errors. This keeps the circuit breaker — which counts every exception,
  untyped (``ai_council_shared.resilience.circuit_breaker``) — from reading
  five bad diagrams in a row as "the sidecar is down".
* **Knowledge is never lost.** An unreachable validator downgrades to
  ``UNVALIDATED`` and the body is stored anyway; a body that cannot be
  parsed but never claimed to be a diagram is downgraded to markdown. Only
  a body that *is* a diagram and *does not* parse is rejected — and then the
  author is told exactly where and why.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
from ai_council_shared.resilience import circuit_breaker, retry_with_backoff

logger = logging.getLogger(__name__)

# Stamped on the node. Not part of ``knowledge_content_hash`` — it describes how
# we looked at the body, not the body itself — so it causes no hash churn.
STATE_VALID = "valid"
STATE_FIXED = "fixed"
STATE_UNVALIDATED = "unvalidated"


# A fence is a LINE that opens with ```mermaid — not the marker appearing anywhere.
# Prose that merely mentions the marker (this project's own ADR text does) is not a
# diagram, and a substring test would stamp every such note "unvalidated". Keep this
# in step with the sidecar (lint.mjs) and DetailPanel.tsx — all three must agree on
# what they are even looking at.
MERMAID_FENCE = re.compile(r"^[ \t]*```mermaid[ \t]*$", re.MULTILINE)


def needs_validation(content: str, fmt: str) -> bool:
    """Whether a body can contain a diagram the UI would try to render.

    The entry's format is not the whole story: ``Markdown.tsx`` renders a
    ```` ```mermaid ```` fence inside *any* markdown body, so a broken fence in a
    plain note fails exactly the same way.
    """
    return fmt == "mermaid" or bool(MERMAID_FENCE.search(content))


@dataclass(frozen=True)
class ValidationOutcome:
    """What the validator decided about one body."""

    content: str
    fmt: str
    state: str
    fixes: list[dict[str, Any]] = field(default_factory=list)

    @property
    def was_fixed(self) -> bool:
        return bool(self.fixes)


class InvalidDiagramError(Exception):
    """A body that means to be a diagram but does not parse.

    Carries a report addressed to whoever wrote it — an agent, usually — so the
    next attempt can be right instead of a guess. Servicer turns it into
    ``GRPCError(INVALID_ARGUMENT)``; api-gateway into a 400; mcp-server into a
    ``<knowledge_error>``.
    """

    def __init__(self, report: str) -> None:
        super().__init__(report)
        self.report = report


def render_report(error: dict[str, Any], fixes: list[dict[str, Any]]) -> str:
    """Turn a validator verdict into something an author can act on."""
    lines = ["Mermaid syntax error — the entry was NOT stored."]

    line_no = error.get("line")
    column = error.get("column")
    where = f"line {line_no}" if line_no else "unknown line"
    if column is not None:
        where += f", column {column}"
    lines.append(f"\n  {where}:")

    snippet = error.get("snippet")
    if snippet:
        lines.extend(f"    {part}" for part in str(snippet).split("\n"))

    message = error.get("message")
    if message:
        lines.append(f"\n  {message}")

    hint = error.get("hint")
    if hint:
        lines.append(f"\n  Cause: {hint}")

    if fixes:
        lines.append("\n  Auto-applied before validating (still did not parse):")
        lines.extend(f"    - {fix.get('message', fix.get('rule', ''))}" for fix in fixes)

    lines.append(
        "\n  Fix the diagram and store it again. Reminder: mermaid has no backslash "
        "escaping — write #quot; for a quote and #59; for a semicolon inside label "
        "or note text.",
    )
    return "\n".join(lines)


class DiagramValidator(Protocol):
    """Contract for the body validator (real + no-op implementations)."""

    async def validate(self, content: str, fmt: str) -> ValidationOutcome:
        """Validate a body, auto-repairing what is safely repairable.

        Raises :class:`InvalidDiagramError` when the body is a diagram that does
        not parse. Never raises for an unreachable validator.
        """
        ...


class NullDiagramValidator:
    """No-op validator — used in tests and when no sidecar URL is configured.

    Bodies pass through untouched and are stamped ``unvalidated`` rather than
    ``valid``: we did not look, and the entry must not claim that we did.
    """

    async def validate(self, content: str, fmt: str) -> ValidationOutcome:
        state = STATE_UNVALIDATED if needs_validation(content, fmt) else STATE_VALID
        return ValidationOutcome(content=content, fmt=fmt, state=state)


class HttpDiagramValidator:
    """Calls the ``diagram-validator`` sidecar."""

    def __init__(self, base_url: str, timeout: float = 10.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        # One pooled client for the process. A fresh AsyncClient per call would open
        # a new connection for every write, and the revalidation sweep issues one per
        # entry.
        self._client = httpx.AsyncClient(timeout=timeout)

    @circuit_breaker("diagram-validator")
    @retry_with_backoff(max_attempts=3, min_wait=0.2, max_wait=2.0)
    async def _post(self, content: str, fmt: str) -> dict[str, Any]:
        response = await self._client.post(
            f"{self._base_url}/validate",
            json={"content": content, "format": fmt},
        )
        response.raise_for_status()
        result: dict[str, Any] = response.json()
        return result

    async def validate(self, content: str, fmt: str) -> ValidationOutcome:
        if not needs_validation(content, fmt):
            return ValidationOutcome(content=content, fmt=fmt, state=STATE_VALID)

        try:
            verdict = await self._post(content, fmt)
        except Exception:
            # The sidecar is unreachable or broken. Storing the body is strictly
            # better than losing it — but it is stamped so nobody, human or
            # agent, mistakes "not checked" for "checked and clean".
            logger.warning(
                "diagram-validator unreachable — storing the body unvalidated",
                exc_info=True,
            )
            return ValidationOutcome(content=content, fmt=fmt, state=STATE_UNVALIDATED)

        fixes: list[dict[str, Any]] = verdict.get("fixes") or []

        if verdict.get("valid"):
            fixed = verdict.get("content", content)
            # The format is a property of the BODY, not of the label the caller
            # attached to it. A body carrying ```mermaid fences IS markdown — that is
            # what a merge produces, and what an author pastes when they fence
            # a diagram by hand. Leaving it labelled `mermaid` is not cosmetic: the
            # format feeds knowledge_content_hash, and the next merge would key off
            # the label and wrap the already-fenced body in a SECOND fence. Nested
            # fences never parse, so that entry would then fail every later merge.
            out_fmt = fmt
            if fmt == "mermaid" and MERMAID_FENCE.search(fixed):
                out_fmt = "markdown"
                fixes = [*fixes, {
                    "rule": "format-downgraded",
                    "message": (
                        "Stored as markdown: the body carries ```mermaid fences, so it "
                        "is a markdown document that contains a diagram, not a diagram."
                    ),
                }]
            return ValidationOutcome(
                content=fixed,
                fmt=out_fmt,
                state=STATE_FIXED if fixes else STATE_VALID,
                fixes=fixes,
            )

        if not verdict.get("looksLikeDiagram") and not verdict.get("fenced"):
            # It never was a diagram — prose that got labelled `mermaid`. Rejecting
            # would throw away someone's writing over a wrong dropdown value.
            #
            # This only works for a BARE body. Prose inside a ```mermaid fence cannot
            # be rescued this way: Markdown.tsx renders every fence through mermaid
            # whatever the entry's format says, so downgrading would leave the reader
            # with the same red box on an entry now stamped "valid". That body is
            # rejected below, with the fence named as the cause.
            logger.info("Body declared as mermaid is not a diagram — storing as markdown")
            return ValidationOutcome(
                content=content,
                fmt="markdown",
                state=STATE_VALID,
                fixes=[{
                    "rule": "format-downgraded",
                    "message": (
                        "Stored as markdown: the body does not declare a mermaid "
                        "diagram type, so it was never going to render as one."
                    ),
                }],
            )

        error = dict(verdict.get("error") or {})
        if not verdict.get("looksLikeDiagram") and verdict.get("fenced"):
            error["hint"] = (
                "A ```mermaid fence holds text that is not a diagram. Every such fence "
                "is rendered as mermaid regardless of the entry's format, so it would "
                "show a parse error. Remove the fence (or make it ```text), or put a "
                "real diagram inside it."
            )
        raise InvalidDiagramError(render_report(error, fixes))
