"""Where each repository of a project starts in a project-root path — what a path glob is read against.

What it does not do, first:

* It does not guess the roots from the graph. The first segment of a stored path is a repository
  only where the analysis wrote it that way — measured 2026-09-23, 26 of 27 base projects do, but
  ``1c82898c`` stores ``packages/…`` under a repository named ``e2e-import-target``, and branch
  overlays store paths with no segment at all. The names come from state-service, which owns the
  ``repositories`` rows; ``Repository.name`` is the directory under the project root and is
  immutable after creation, which is what makes a cache safe.
* It does not make an unreachable state-service an outage of convention delivery. A failed lookup
  serves the last answer it had, or none — and with no roots a glob is compared with the caller's
  spelling exactly, which is how every path rule behaved before ADR-148. The failure is logged.
* It does not notice a repository added within the cache's lifetime: for up to :data:`TTL_S` a
  path in that repository is matched with its segment unread.

Why it exists (ADR-148): callers spell one file several ways — the graph and a task stand from the
project root (``ai-council/services/…``), the host hook and the reviewer usually from the
repository root (``services/…``) — and ``ai_council_shared.pattern_matching.path_matches_globs``
can only read the repository segment off a path when it knows the repositories' names.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from ai_council_proto.ai_council.state.v1 import ListRepositoriesRequest, StateServiceStub
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    is_upstream_fault_or_connection_error,
)
from ai_council_shared.resilience import circuit_breaker, retry_with_backoff

__all__ = ["LOOKUP_TIMEOUT_S", "TTL_S", "forget_all", "repo_roots"]

logger = logging.getLogger(__name__)

#: How long one project's answer is served without asking again. Names never change once created,
#: so the only thing a longer life costs is noticing a newly added repository later.
TTL_S = 300.0

#: One lookup's transport deadline. Shorter than the generic default on purpose: this is a
#: best-effort enrichment on the convention-delivery path, and a slow state-service must cost the
#: reader a spelling, never the delivery the hook is waiting for.
LOOKUP_TIMEOUT_S = 2.0


@dataclass(frozen=True)
class _Answer:
    at: float
    roots: tuple[str, ...]


_answers: dict[str, _Answer] = {}


@circuit_breaker("state-service:list-repositories")
@retry_with_backoff(
    max_attempts=2, min_wait=0.05, max_wait=0.2, retry_if=is_upstream_fault_or_connection_error,
)
async def _repository_names(state_service_host: str, project_id: str) -> tuple[str, ...]:
    stub, channel = create_stub(StateServiceStub, state_service_host)
    try:
        resp = await stub.list_repositories(
            ListRepositoriesRequest(project_id=project_id), timeout=LOOKUP_TIMEOUT_S,
        )
    finally:
        await close_channel_safely(channel)
    return tuple(sorted({repo.name for repo in resp.repositories if repo.name}))


async def repo_roots(state_service_host: str, project_id: str) -> tuple[str, ...]:
    """The directory names of *project_id*'s repositories — ``()`` when they cannot be known.

    Served from a per-project cache for :data:`TTL_S`; on a failed lookup the last answer is served
    even past its lifetime, since a stale list of immutable names is still right about every
    repository it names.
    """
    if not project_id:
        return ()
    now = time.monotonic()
    cached = _answers.get(project_id)
    if cached is not None and now - cached.at < TTL_S:
        return cached.roots
    try:
        roots = await _repository_names(state_service_host, project_id)
    except Exception:  # noqa: BLE001 — an outage degrades the spelling, never the delivery
        logger.warning(
            "Could not list the repositories of project %s — path globs are compared with the "
            "caller's spelling of a path until state-service answers",
            project_id, exc_info=True,
        )
        return cached.roots if cached is not None else ()
    _answers[project_id] = _Answer(at=now, roots=roots)
    return roots


def forget_all() -> None:
    """Drop every cached answer — for tests, which must not see another test's projects."""
    _answers.clear()
