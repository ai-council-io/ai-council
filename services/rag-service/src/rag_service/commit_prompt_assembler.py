"""Council-side commit-message prompt assembler (T8.2.b.1, ADR-024/025).

This module is the Council-side glue between the project's stored
``commit-message-format`` convention (Neo4j) and the bridge runner-core
prompt builder (claude-bridge :: ``build_commit_message_prompt``).

Why it lives in rag-service
---------------------------

rag-service already owns:

  * the GraphServiceStub channel pattern (``_fetch_graph_data`` in
    ``grpc_server.py``),
  * the LLM-domain bounded context (per ``no-god-service`` /
    ``no-smart-api-gateway`` conventions, the api-gateway must NOT
    fetch from graph + run the LLM by itself).

A new dedicated «commit-message» service would be over-engineering for
a single endpoint. T8.2 keeps the orchestration in rag-service; future
features that need similar prompt assembly (e.g. PR description draft)
land here too.

Fallback contract
-----------------

The «Generate Message» button must NOT break because of unrelated
graph-service blips. Any failure on the convention-fetch path —
graph unreachable, malformed JSON, missing convention, payload not a
list — falls back to ``convention_text=None`` so the bridge's built-in
``_FALLBACK_CONVENTION`` paragraph is used instead. The diff itself is
the source of truth; the convention is enrichment, not prerequisite.

The single exception is an empty diff — that's a real caller bug
(no staged changes to summarise), surfaces as ``ValueError`` from the
builder, and we let it propagate. The orchestrator (T8.2.b.3) catches
it and renders a 400.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Protocol

from ai_council_proto.ai_council.graph.v1 import (
    DomainJsonResponse,
    GraphServiceStub,
    ProjectRequest,
)
from ai_council_shared.grpc_client import (
    one_shot_call,
)
from claude_bridge.commit_message import build_commit_message_prompt

from rag_service.config import settings

logger = logging.getLogger(__name__)


_CONVENTION_NAME = "commit-message-format"


class _SupportsGetProjectConventions(Protocol):
    """Subset of ``GraphServiceStub`` we depend on.

    Tests inject lightweight stubs implementing only this method;
    production wires through the real betterproto stub.
    """

    async def get_project_conventions(
        self, request: ProjectRequest
    ) -> DomainJsonResponse: ...


# Factory type alias — sync callable returning a stub-shaped object.
# Production default closes the gRPC channel after a single call;
# tests inject a no-op factory pointing at a fake.
GraphStubFactory = Callable[[], _SupportsGetProjectConventions]


async def assemble_commit_message_prompt(
    *,
    project_id: str,
    diff: str,
    recent_commits: list[str] | None = None,
    caller_user_id: str = "",
    graph_stub_factory: GraphStubFactory | None = None,
) -> str:
    """Return the one-shot commit-message prompt for a task's staged diff.

    Tries to enrich with the project's ``commit-message-format``
    convention; on any failure on that path, falls back silently to
    the bridge built-in paragraph.

    Args:
        project_id: AI Council project id (the task's parent project).
        diff: ``git diff --staged`` output. Empty/whitespace-only raises
            ``ValueError`` from the underlying builder — fail fast.
        recent_commits: Optional last few commit messages for style
            reference; forwarded as-is to the builder.
        caller_user_id: Forwarded to ``ProjectRequest.caller_user_id``
            so draft-convention filtering works when the user has a
            personal draft of ``commit-message-format``.
        graph_stub_factory: Override for the GraphServiceStub source.
            Defaults to ``_default_graph_stub_factory`` (real channel).
    """
    # Validate diff first — the convention fetch is one gRPC round-trip
    # to graph-service and we don't want to spend it on a request that
    # the builder will reject anyway. Same ValueError surfaces either
    # way; doing it early just saves the RPC.
    if not diff.strip():
        msg = "diff must be non-empty (nothing to summarise)"
        raise ValueError(msg)

    convention_text = await _fetch_commit_message_convention(
        project_id=project_id,
        caller_user_id=caller_user_id,
        graph_stub_factory=graph_stub_factory or _default_graph_stub_factory,
    )
    return build_commit_message_prompt(
        diff=diff,
        convention_text=convention_text,
        recent_commits=recent_commits,
    )


async def _fetch_commit_message_convention(
    *,
    project_id: str,
    caller_user_id: str,
    graph_stub_factory: GraphStubFactory,
) -> str | None:
    """Return the ``commit-message-format`` description, or ``None`` to fall back."""
    try:
        stub = graph_stub_factory()
        resp = await stub.get_project_conventions(
            ProjectRequest(project_id=project_id, caller_user_id=caller_user_id),
        )
        payload_raw = resp.json_payload or "[]"
        payload = json.loads(payload_raw)
        if not isinstance(payload, list):
            logger.warning(
                "commit_prompt_assembler: graph returned non-list "
                "conventions payload — falling back to built-in",
                extra={"project_id": project_id, "type": type(payload).__name__},
            )
            return None
        for entry in payload:
            if not isinstance(entry, dict):
                continue
            if entry.get("name") == _CONVENTION_NAME:
                description = entry.get("description")
                if isinstance(description, str) and description.strip():
                    return description
                # Convention exists but description is empty/non-string
                # — same fallback path as missing convention.
                return None
        # No commit-message-format convention in this project.
        return None
    except Exception:
        logger.warning(
            "commit_prompt_assembler: failed to fetch convention "
            "%r for project %s — falling back to built-in",
            _CONVENTION_NAME, project_id, exc_info=True,
        )
        return None


def _default_graph_stub_factory() -> _SupportsGetProjectConventions:
    """Production graph stub source — open + close a channel per call.

    Mirrors the pattern in ``grpc_server.py`` (``_fetch_graph_data``):
    short-lived channel through the shared `create_channel` helper, so
    we comply with the `gRPC channels only via shared helpers`
    convention. The caller closes the channel via ``finally`` after the
    single RPC. Only one RPC per «Generate Message» click — no need to
    pool the channel.
    """
    # Late binding via a thin wrapper so the channel survives until the
    # awaited RPC completes, then closes. We model that with a small
    # wrapper class instead of returning a plain Stub (which would
    # leave the channel open + leaked).
    return _OneShotGraphStub()


class _OneShotGraphStub:
    """T31 locals-only pattern — channel + stub never on self."""

    async def get_project_conventions(
        self, request: ProjectRequest
    ) -> DomainJsonResponse:
        return await one_shot_call(
            GraphServiceStub,
            settings.graph_service_host,
            lambda stub: stub.get_project_conventions(request),
        )
