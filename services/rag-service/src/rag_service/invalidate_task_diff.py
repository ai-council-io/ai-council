"""Drop the cached task diff after a successful push.

## Why a push has to evict, when a commit does not

The workspace diff cache is keyed on the identity the agent reports —
``task_workspace:{task_id}:{head_sha}:{wt_hash}``. A commit moves ``head_sha``,
so the next read misses and re-fetches by construction. **A push moves
neither**: the same commits, the same working tree, the same key. Only the
REMOTE moved.

So without this eviction, everything a push changes — ``commits_ahead``, the
``commits_ahead_basis``, and the ``pushed`` flag on every commit in the
timeline — keeps its pre-push value for the whole cache TTL (an hour by
default). The operator pushes successfully and the panel goes on saying
"3 commits not on origin", which is the same class of lie as the count that
was never computed: the number is stale rather than absent, so nothing in the
UI can tell.

## Where the "must not fail the push" guarantee lives — and where it does NOT

Not here. This function RAISES on failure, and ``push_for_task`` swallows it at
the call site.

The first version put the swallow in here, and a test of the injected seam
caught why that is wrong: the invariant is a property of the CALL SITE ("the
push already landed, so nothing after it may fail it"), not of one
implementation of the call. With the swallow inside, any other implementation
— a different transport, a fake, a future batching wrapper — silently drops the
guarantee, and nothing says so. Moving it out means the rule holds for whatever
is passed in.
"""
from __future__ import annotations

import logging

from ai_council_proto.ai_council.task_workspace.v1 import (
    InvalidateTaskDiffRequest,
    TaskWorkspaceServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub

from rag_service.config import settings

logger = logging.getLogger(__name__)

__all__ = ["invalidate_task_diff"]


async def invalidate_task_diff(task_id: str) -> bool:
    """Evict the cached diff for ``task_id``. True when something was dropped.

    Raises on transport failure — the caller decides what that costs. See the
    module docstring for why the swallow is not here.
    """
    if not task_id:
        return False
    channel = None
    try:
        stub, channel = create_stub(
            TaskWorkspaceServiceStub, settings.task_workspace_service_host,
        )
        resp = await stub.invalidate_task_diff(
            InvalidateTaskDiffRequest(task_id=task_id),
        )
        return bool(resp.evicted)
    finally:
        if channel is not None:
            # `close_channel_safely`, not a `getattr` on `close` — reaching for
            # the method by lookup re-implements, at every call site, the
            # version difference the helper exists to hide. Pinned by
            # tests/unit/test_grpc_channel_convention.py.
            await close_channel_safely(channel)
