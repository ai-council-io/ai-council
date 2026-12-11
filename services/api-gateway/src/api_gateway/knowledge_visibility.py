"""The gateway's readers of the vector index hand on only the knowledge their caller may see.

What this does NOT do: decide. graph-service owns the rule (`delivery_visibility_filter`) and
`ai_council_shared.knowledge_visibility` asks it; this module is the gateway's side of that call —
the caller's identity in, an HTTP answer out when the question cannot be asked.

Three routes read Qdrant and return knowledge rows: `/knowledge-similar`, `/semantic-search` and
`/token-search`. Qdrant filters by `project_id` alone, so each handed on another user's draft, a
deleted entry and an unreviewed machine draft alike (ADR-126). The caller IS known here, so an owner
still finds their own drafts.

The caller's LINE travels with the question (BR-4.5b): `search_line` reads the coordinates the listing reads
(``branch``, ``repo_id``, ``base`` and ``task_id``), and graph-service answers on them. A caller that sends none gets
the default branch's view, as the listing gives it.

When graph-service cannot be asked the route answers 503 with the cause — never the unchecked rows,
which is the leak, and never the rows silently removed, which reads as "the base has nothing on
this": the exact sentence this product tells every agent to trust.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Annotated, TypeVar

from ai_council_shared.knowledge_visibility import (
    ReaderLine,
    admitted,
    is_knowledge_fqn,
    visible_knowledge_fqns,
)
from fastapi import Depends, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.reader_at import NOWHERE, ReaderAt, reader_at

logger = logging.getLogger(__name__)

_Row = TypeVar("_Row")


def search_line(reader: Annotated[ReaderAt, Depends(reader_at)] = NOWHERE, task_id: str = "") -> ReaderLine:
    """Where the caller of a search stands, as the query states it — the listing's coordinates, forwarded as sent."""
    return ReaderLine(branch=reader.branch, repo_id=reader.repo_id, task_id=task_id, base=reader.base)


async def keep_visible_knowledge(
    request: Request,
    project_id: str,
    rows: Sequence[_Row],
    point_of: Callable[[_Row], tuple[str, str]],
    *,
    line: ReaderLine,
) -> list[_Row]:
    """``rows`` without the knowledge rows this caller may not see; other rows pass untouched.

    ``point_of`` reads the point a row was found at: its fqn, and the revision it was built from (`point_revision` of
    its payload) — a point of another line's revision passes only to a caller who gets that text (ADR-233, BR-4.5).
    ``line`` is where the caller stands (:func:`search_line`)."""
    points = [point_of(row) for row in rows]
    wanted = [fqn for fqn, _revision in points if is_knowledge_fqn(fqn)]
    if not wanted:
        return list(rows)
    try:
        visible = await visible_knowledge_fqns(
            request.app.state.grpc_pool.graph, project_id, wanted,
            caller_user_id=str(getattr(request.state, "user_id", "") or ""), line=line,
        )
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        raise _withheld(project_id, exc) from exc
    return [
        row for row, (fqn, rev) in zip(rows, points, strict=True) if admitted(project_id, fqn, visible, revision=rev)
    ]


def _withheld(project_id: str, exc: Exception) -> HTTPException:
    """The 503 a search answers when who may see its knowledge rows could not be asked — logged with its cause."""
    logger.warning("Visibility check for knowledge search results failed (project %s)", project_id, exc_info=exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=(
            "knowledge entries were found but who may see them could not be checked "
            f"(graph-service: {exc}); they are withheld rather than shown unchecked"
        ),
    )
