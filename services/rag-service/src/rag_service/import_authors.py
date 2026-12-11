"""Author resolution for bundle import (T12.2.b, P12.2).

Per ``knowledge/note/b1f9404e39d64bfab20365ec3b29e08a`` §7 step 2, every email in the bundle's
``authors[]`` array is resolved against the **target** Council:

  1. ``state.GetUserByEmail(email)`` — found → use that user's UUID.
  2. Not found → create a read-only placeholder via
     ``state.CreateUser`` with a random unguessable password and
     ``role="imported-placeholder"`` so audit / UI can distinguish
     imported placeholder accounts from real operators.
  3. Blank emails (the bundle sentinel for «source had a user UUID
     we couldn't resolve to an email») → skipped; surfaced as
     ``blank_emails_skipped`` for operator visibility.

This module is intentionally narrow:

* No FQN rekey (that's :mod:`ai_council_shared.export.rekey`).
* No graph mutations (those happen in the T12.2.c orchestration
  handler after this resolution returns).
* No multi-import dedup (callers feed deduped author lists — the
  bundle's ``authors[]`` is already sorted + de-duped per the
  envelope contract).

Channel lifecycle
-----------------

The state-service stub is opened once for the whole resolution and
closed in ``finally``.  One channel per call keeps the
no-chatty-IPC convention honest while not holding a channel across
the slow graph-service round-trip that runs after this module
(orchestrator-side composition lives in T12.2.c).

Concurrent-import race
----------------------

Two importers landing simultaneously could both observe «email not
found», both attempt ``CreateUser``, and the second loses with
``ALREADY_EXISTS``.  The handler catches that and re-fetches —
state-service is the linearisation point, the second importer just
adopts the first's placeholder UUID rather than failing the whole
import.

Sequential vs parallel
----------------------

Authors are resolved sequentially (one ``await`` per email) — for
the typical bundle (<10 authors) the latency is negligible.  For
very large bundles a future enhancement could fan out via
``asyncio.gather`` at the cost of more concurrent ALREADY_EXISTS
races on the placeholder-create path.  Deferred until measured.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ai_council_proto.ai_council.state.v1 import (
    CreateUserRequest,
    GetUserByEmailRequest,
    StateServiceStub,
)
from ai_council_shared.export import ImportedAuthor
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from grpclib import GRPCError
from grpclib import Status as GRPCStatus

from rag_service.config import settings

if TYPE_CHECKING:
    from grpclib.client import Channel


# Role tag on the user row.  Distinguishes placeholders created by
# the importer from regular operator accounts so audit + UI can
# render them differently.  Also used by future cleanup workflows
# that may sweep unreferenced placeholders.
PLACEHOLDER_ROLE = "imported-placeholder"

# Token bytes for the placeholder password.  256 bits of entropy
# encoded base64-url ≈ 43 ASCII chars — comfortably above any
# realistic MIN_PASSWORD_LENGTH state-service might enforce
# (current minimum is 8).  Placeholder accounts never authenticate;
# the password exists only because the schema requires one.
_PASSWORD_TOKEN_BYTES = 32


@dataclass(frozen=True)
class AuthorResolution:
    """Output of :func:`resolve_authors_to_uuids`.

    ``email_to_uuid`` is keyed by EMAIL (not by source-bundle id) so
    the import pipeline can rewrite per-entry ``author_emails`` to
    target Council UUIDs via a single lookup.
    """

    email_to_uuid: dict[str, str] = field(default_factory=dict)
    placeholders_created: int = 0
    blank_emails_skipped: int = 0


class AuthorResolutionError(Exception):
    """Wraps any transport / state-service failure during resolution.

    Caller (T12.2.c) maps to ``ExportFailedError`` → UNAVAILABLE for
    the rag-service RPC handler, preserving the chain's error model.
    """


StateStubFactory = Callable[[], tuple[StateServiceStub, "Channel | Any"]]


def _default_state_stub() -> tuple[StateServiceStub, Channel | Any]:
    return create_stub(StateServiceStub, settings.state_service_host)


async def resolve_authors_to_uuids(
    authors: list[ImportedAuthor],
    *,
    state_stub_factory: StateStubFactory | None = None,
) -> AuthorResolution:
    """Resolve each author's email to a target-Council user UUID.

    Pure I/O around the state-service stub.  Returns a snapshot
    suitable for the import handler to feed into per-entry
    ``author_emails`` → ``author_ids`` mapping during graph upsert.
    """
    if not authors:
        return AuthorResolution()

    factory = state_stub_factory or _default_state_stub
    stub, channel = factory()
    try:
        email_to_uuid: dict[str, str] = {}
        placeholders_created = 0
        blank_emails_skipped = 0
        seen: set[str] = set()

        for author in authors:
            # ``.strip()`` defensively — whitespace-only emails would
            # otherwise hit GetUserByEmail with a space-padded string
            # (spurious not_found → spurious placeholder).  Real
            # exports won't have these; the trim guards against hand-
            # edited / malformed bundles.
            email = author.email.strip() if author.email else ""
            if not email:
                # Spec §7 step 2: blank-email sentinel from source
                # bundle — author couldn't be resolved at export.
                # Nothing the importer can do; skip + count.
                blank_emails_skipped += 1
                continue
            if email in seen:
                # Bundle's authors[] is sorted+deduped per envelope
                # contract, but defensive — the SAME email twice in
                # input means one GetUserByEmail call, not two.
                continue
            seen.add(email)

            uuid, was_created = await _resolve_one(stub, email)
            email_to_uuid[email] = uuid
            if was_created:
                placeholders_created += 1

        return AuthorResolution(
            email_to_uuid=email_to_uuid,
            placeholders_created=placeholders_created,
            blank_emails_skipped=blank_emails_skipped,
        )
    finally:
        await close_channel_safely(channel)


async def _resolve_one(
    stub: StateServiceStub, email: str,
) -> tuple[str, bool]:
    """Return ``(uuid, created_placeholder)`` for the email.

    Created-placeholder flag is False whenever the user already
    existed — including the ALREADY_EXISTS race case where another
    importer's placeholder landed between our GetUserByEmail and
    CreateUser.
    """
    try:
        existing = await stub.get_user_by_email(GetUserByEmailRequest(email=email))
    except GRPCError as exc:
        raise AuthorResolutionError(
            f"state.GetUserByEmail({email!r}) failed: {exc.message or exc.status}",
        ) from exc
    except Exception as exc:
        raise AuthorResolutionError(
            f"state.GetUserByEmail({email!r}) failed: {exc}",
        ) from exc

    if existing.found:
        return existing.user.id, False

    try:
        created = await stub.create_user(
            CreateUserRequest(
                email=email,
                # Default placeholder display name to the email itself
                # for traceability.  Operator can rename later via the
                # users admin UI.
                name=email,
                password=secrets.token_urlsafe(_PASSWORD_TOKEN_BYTES),
                role=PLACEHOLDER_ROLE,
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.ALREADY_EXISTS:
            # Concurrent-import race: another importer's placeholder
            # landed first.  Re-fetch to get the winner's UUID rather
            # than failing the whole import.
            try:
                refetch = await stub.get_user_by_email(
                    GetUserByEmailRequest(email=email),
                )
            except Exception as inner:
                raise AuthorResolutionError(
                    f"state.GetUserByEmail({email!r}) re-fetch after "
                    f"CreateUser ALREADY_EXISTS failed: {inner}",
                ) from inner
            if not refetch.found:
                # State-service reported ALREADY_EXISTS but the user
                # vanished between attempts — inconsistent, raise.
                # ``from exc`` keeps the original ALREADY_EXISTS in the
                # chain so structured logs show both halves of the race.
                raise AuthorResolutionError(
                    f"state inconsistent: CreateUser({email!r}) returned "
                    "ALREADY_EXISTS but follow-up GetUserByEmail "
                    "reported not found",
                ) from exc
            return refetch.user.id, False
        raise AuthorResolutionError(
            f"state.CreateUser({email!r}) failed: {exc.message or exc.status}",
        ) from exc
    except Exception as exc:
        raise AuthorResolutionError(
            f"state.CreateUser({email!r}) failed: {exc}",
        ) from exc

    return created.user.id, True


__all__ = [
    "PLACEHOLDER_ROLE",
    "AuthorResolution",
    "AuthorResolutionError",
    "resolve_authors_to_uuids",
]
