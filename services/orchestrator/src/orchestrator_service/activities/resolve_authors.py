"""Temporal activity: resolve author UUIDs → emails (P0.3.c).

Part of the APOC-on-mutation export pipeline (ADR-023 durability layer 2).
Envelope builder in ``ai_council_shared.export`` needs ``{uuid: email}`` to
render ``authors[]`` and per-entry ``authors``/``draft_owner_email`` fields.
Resolution happens here — in an activity, not inline in the builder — so the
builder stays I/O-free and tests stay deterministic.

Failure semantics mirror export-format §4.authors: every resolution error
degrades silently to ``email=""`` in the envelope. Concretely that means

* any failed ``BatchGetUsers`` call (transport, timeout, refusal) → logged
  with its traceback, return ``{}``; envelope writes empty emails for every
  author, workflow continues.
* Missing user IDs (deleted/unknown, or not a UUID at all) → simply absent
  from the returned dict (state-service drops them server-side). Envelope uses
  ``dict.get(..., "")`` so the behaviour is identical.

Critically, mutation workflows signalling the debouncer must NEVER be
blocked by an author lookup problem — backup-path errors in the export
pipeline must not cascade to the primary create/update/delete path.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.state.v1 import (
    BatchGetUsersRequest,
    StateServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@activity.defn
async def resolve_authors_to_emails(author_ids: list[str]) -> dict[str, str]:
    """The authors map as an activity: see :func:`emails_of`."""
    return await emails_of(author_ids)


def _unique(author_ids: list[str]) -> list[str]:
    """The ids once each, in order. A single convention can carry a ``draft_owner_id`` that duplicates an
    entry in ``author_ids`` — no point asking state-service twice."""
    return list(dict.fromkeys(uid for uid in author_ids if uid))


async def emails_of(author_ids: list[str]) -> dict[str, str]:
    """Batch-resolve author UUIDs to current emails.

    Empty input short-circuits without opening a channel. gRPC failures are
    logged as warnings with their traceback and swallowed — the export
    envelope tolerates an empty mapping (§4.authors).
    """
    unique_ids = _unique(author_ids)
    if not unique_ids:
        return {}

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        try:
            resp = await stub.batch_get_users(
                BatchGetUsersRequest(ids=unique_ids),
            )
        except Exception:
            logger.warning(
                "Author resolver: BatchGetUsers call to state-service failed for %d ids; "
                "degraded to an empty mapping, every author is exported with an empty e-mail",
                len(unique_ids),
                exc_info=True,
            )
            return {}

        resolved = {u.id: u.email for u in resp.users}
        missing = [uid for uid in unique_ids if uid not in resolved]
        if missing:
            logger.warning(
                "Author resolver: %d of %d ids unresolved: %s",
                len(missing),
                len(unique_ids),
                missing,
            )
        return resolved
    finally:
        await close_channel_safely(channel)
