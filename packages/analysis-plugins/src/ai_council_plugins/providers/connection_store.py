"""Read a stored external-source connection, telling "no row" from "could not read it".

A connection lives in state-service ``system_config`` as one encrypted JSON value
per source (``analysis_source.<source_id>``, ADR-040 phase 4). Reading it has FOUR
outcomes, and collapsing any two of them has already cost this product:

* ``FOUND``      — a row that parses into a usable :class:`SourceConfig`;
* ``ABSENT``     — no row: nothing is configured;
* ``UNREADABLE`` — the store did not answer, or answered that it cannot decrypt
  the row. This is NOT absence: the connection may be perfectly healthy;
* ``MALFORMED``  — a row exists but does not parse into a usable connection.

Both readers this replaces (analysis-worker and scan-service each had one) swallowed
every gRPC error with ``except Exception: continue``, so a restarting state-service
or a rotated-out encryption key read exactly like "SonarQube is not configured".
Every consumer acts wrongly on that answer: the pipeline silently skips the source
(a green run with no findings), and the SonarQube provisioner would write a fresh
connection over one it merely failed to read — an external instance included.

The rule lives HERE, once, because both services must give the same answer; each
service supplies only its own gRPC plumbing as ``fetch`` (its settings, its stub).
This package deliberately does not import the generated proto: ``fetch`` returns
anything with ``found`` and ``value``.

Nothing here ever returns the secret in a message: ``detail`` is built from status
and server text, and ``fingerprint`` is a digest of the stored value, so a caller
can detect a concurrent edit without holding the plaintext twice.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

import structlog
from ai_council_shared.grpc_client import is_upstream_fault_or_connection_error
from ai_council_shared.resilience import retry_with_backoff

from ai_council_plugins.providers.connection import (
    SourceConfig,
    parse_source_connection,
    system_config_key,
)

logger = structlog.get_logger(__name__)


class StoredValue(Protocol):
    """The two fields of state-service's ``GetSystemConfigResponse`` this reads."""

    found: bool
    value: str


#: ``system_config`` key -> the store's answer. Raises on a failed call.
FetchSystemConfig = Callable[[str], Awaitable[StoredValue]]


class ReadOutcome(StrEnum):
    """What reading one stored connection established."""

    FOUND = "found"
    ABSENT = "absent"
    UNREADABLE = "unreadable"
    MALFORMED = "malformed"


@dataclass(frozen=True)
class StoredConnection:
    """One source's stored connection, as far as the store let us see it.

    ``config`` is set only for ``FOUND``. ``fingerprint`` is set whenever a row
    exists (``FOUND`` or ``MALFORMED``) — a writer compares it before and after
    its own work to refuse overwriting an edit it did not see. ``detail`` explains
    ``UNREADABLE`` / ``MALFORMED`` in words an operator can act on.

    ``transient`` qualifies ``UNREADABLE``: True when the store merely did not
    answer (a restarting peer — waiting may help), False when it answered that it
    cannot serve the row (an undecryptable value — waiting will not).
    """

    source_id: str
    outcome: ReadOutcome
    config: SourceConfig | None = None
    fingerprint: str = ""
    detail: str = ""
    transient: bool = False


class ConnectionStoreUnavailableError(RuntimeError):
    """At least one stored connection could not be read.

    Raised instead of pretending the connection is absent. Its message names every
    unreadable source and the store's own reason, so it can be rendered verbatim.
    """

    def __init__(self, unreadable: Sequence[StoredConnection]) -> None:
        self.unreadable = list(unreadable)
        reasons = "; ".join(f"{c.source_id}: {c.detail}" for c in self.unreadable)
        super().__init__(
            "the stored analysis-source connection could not be read "
            f"(state-service system_config) — {reasons}",
        )


def stored_value_fingerprint(value: str) -> str:
    """Digest of a stored plaintext value — comparable, and never the secret."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _describe_failure(exc: BaseException) -> str:
    """``STATUS: message`` for a gRPC error, ``Type: text`` for anything else.

    Duck-typed on ``status``/``message`` so this package need not import grpclib.
    """
    status = getattr(exc, "status", None)
    status_name = getattr(status, "name", None)
    if status_name:
        return f"{status_name}: {getattr(exc, 'message', None) or 'no message'}"
    return f"{type(exc).__name__}: {exc}"


async def read_source_connection(
    source_id: str, *, fetch: FetchSystemConfig,
) -> StoredConnection:
    """Read ``source_id``'s stored connection through ``fetch``. Never raises."""
    key = system_config_key(source_id)

    @retry_with_backoff(
        max_attempts=3, min_wait=0.5, max_wait=3.0,
        # An idempotent read: a restarting peer earns a short retry; a client-fault
        # status (FAILED_PRECONDITION for an undecryptable row) is an answer.
        retry_if=is_upstream_fault_or_connection_error,
    )
    async def _fetch() -> StoredValue:
        return await fetch(key)

    try:
        resp = await _fetch()
    except Exception as exc:  # noqa: BLE001 — a failed read is an outcome here, never a crash
        detail = _describe_failure(exc)
        logger.warning("stored connection unreadable", key=key, detail=detail)
        return StoredConnection(
            source_id, ReadOutcome.UNREADABLE, detail=detail,
            transient=is_upstream_fault_or_connection_error(exc),
        )

    if not resp.found:
        return StoredConnection(source_id, ReadOutcome.ABSENT)

    fingerprint = stored_value_fingerprint(resp.value)
    config = parse_source_connection(source_id, resp.value)
    if config is None:
        return StoredConnection(
            source_id, ReadOutcome.MALFORMED, fingerprint=fingerprint,
            detail=(
                f"{key} holds a value that is not a usable connection "
                "(expected a JSON object with url and token)"
            ),
        )
    return StoredConnection(
        source_id, ReadOutcome.FOUND, config=config, fingerprint=fingerprint)


async def read_source_connections(
    source_ids: Iterable[str], *, fetch: FetchSystemConfig,
) -> list[StoredConnection]:
    """Read every source in ``source_ids`` through ``fetch``."""
    return [await read_source_connection(s, fetch=fetch) for s in source_ids]


def require_readable(stored: Sequence[StoredConnection]) -> list[StoredConnection]:
    """Return ``stored`` unchanged, or raise when any row could not be read.

    For callers whose only safe move on an unread row is to stop — never to carry
    on as if the source were not configured.
    """
    unreadable = [c for c in stored if c.outcome is ReadOutcome.UNREADABLE]
    if unreadable:
        raise ConnectionStoreUnavailableError(unreadable)
    return list(stored)


def usable_configs(stored: Sequence[StoredConnection]) -> list[SourceConfig]:
    """The usable connections among ``stored`` after :func:`require_readable`.

    A malformed row is skipped with a warning: it exists, but carries nothing a
    pipeline can run against, and saying so beats a silent skip.
    """
    out: list[SourceConfig] = []
    for connection in require_readable(stored):
        if connection.outcome is ReadOutcome.MALFORMED:
            logger.warning(
                "stored connection ignored",
                source_id=connection.source_id, detail=connection.detail,
            )
        elif connection.config is not None:
            out.append(connection.config)
    return out
