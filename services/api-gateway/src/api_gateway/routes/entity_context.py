"""Routes for entity context — breadcrumb, smells, patterns, arch group.

Thin proxy — all Cypher queries live in graph-service,
source snippets are read by parser-service (filesystem access).
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Annotated

from ai_council_proto.ai_council.graph.v1 import (
    GetEntityContextRequest,
)
from ai_council_proto.ai_council.parser.v1 import ReadSourceSnippetRequest
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest as ProtoGetProject,
)
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.grpc_clients import GRPCClientPool
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.reader_at import NOWHERE, ReaderAt, reader_at
from api_gateway.schemas.entity_context import EntityContextResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["entity-context"])

# Upper bound a caller may ask for; parser-service enforces its own ceiling on
# top. The default is NOT a number of lines — omitting the parameter means
# "the entity in full", because a code viewer that stops at an arbitrary line
# is a viewer nobody can read code in (this was 50 until 2026-08-17).
MAX_SNIPPET_LINES = 5000


@dataclass(frozen=True)
class _Source:
    """What the Code screen shows for an entity's source — or the sentence saying why it cannot.

    No snippet and no reason means the entity has no source of its own (a directory, a package);
    an empty snippet is an empty file.
    """

    snippet: str | None = None
    total_lines: int = 0
    truncated: bool = False
    unavailable_reason: str | None = None

    def fields(self) -> dict[str, object]:
        return {
            "source_snippet": self.snippet,
            "source_total_lines": self.total_lines,
            "source_truncated": self.truncated,
            "source_unavailable_reason": self.unavailable_reason,
        }


def _cause(exc: BaseException) -> str:
    if isinstance(exc, GRPCError):
        return str(exc.message or exc.status.name)
    return str(exc) or type(exc).__name__


async def _resolve_project_path(grpc_pool: object, project_id: str) -> tuple[str, str | None]:
    """The project's directory on disk, or ``("", reason)`` saying why it is not known."""
    try:
        resp = await grpc_pool.state.get_project(  # type: ignore[union-attr]
            ProtoGetProject(id=project_id)
        )
    except Exception as exc:
        logger.warning("GetProject %s failed while reading an entity's source", project_id, exc_info=True)
        return "", f"the project's location could not be read from state-service: {_cause(exc)}"
    path = str(resp.project.path or "")
    return (path, None) if path else ("", "the project has no location on disk to read source from")


async def _read_snippet_via_parser(
    grpc_pool: object,
    project_path: str,
    file_path: str,
    start_line: int,
    loc: int,
    max_lines: int,
) -> _Source:
    """Delegate source snippet reading to parser-service.

    The extent travels with the text so the caller can say "50 of 182 lines" instead of silently
    handing over a cut-off file. parser-service refuses a snippet it cannot read with a sentence
    naming why (a file gone from disk, a changed file, a path outside its mounts), and that sentence
    is what the screen shows.
    """
    try:
        resp = await grpc_pool.parser.read_source_snippet(  # type: ignore[union-attr]
            ReadSourceSnippetRequest(
                project_path=project_path,
                file_path=file_path,
                start_line=start_line,
                loc=loc,
                max_lines=max_lines,
            )
        )
    except GRPCError as exc:
        return _Source(unavailable_reason=_cause(exc))
    except Exception as exc:
        logger.warning("ReadSourceSnippet for %s failed", file_path, exc_info=True)
        return _Source(unavailable_reason=f"parser-service did not answer: {_cause(exc)}")
    return _Source(
        snippet=resp.content,
        total_lines=resp.total_lines,
        truncated=resp.lines_returned < resp.total_lines,
    )


def _entity_loc(entity: dict[str, object], start_line: int, end_line: object) -> int:
    """How many lines the entity spans; 0 reads to the end of the file.

    Prefers ``end_line`` for precise boundaries and falls back to ``loc``. A File's extent is the
    file itself: its ``loc`` is a metric written at analysis time, so 0 lets parser-service read to
    EOF rather than trusting a line count from days ago.
    """
    if entity.get("node_type") == "File":
        return 0
    if isinstance(end_line, int) and end_line:
        return end_line - start_line + 1
    props = entity.get("properties")
    loc = props.get("loc") if isinstance(props, dict) else None
    return loc if isinstance(loc, int) else 0


async def _read_source(
    grpc_pool: object,
    data: dict[str, object],
    project: tuple[str, str | None],
    max_lines: int,
) -> _Source:
    entity = data.get("entity")
    entity = entity if isinstance(entity, dict) else {}
    file_path = data.get("file_path")
    if not isinstance(file_path, str) or not file_path:
        return _Source()
    start_line = entity.get("start_line") or data.get("start_line")
    if not isinstance(start_line, int):
        node_type = entity.get("node_type") or "entity"
        return _Source(unavailable_reason=(
            f"the graph holds no start line for this {node_type} in {file_path}, "
            "so its lines cannot be found"
        ))
    project_path, unknown = project
    if unknown:
        return _Source(unavailable_reason=unknown)
    loc = _entity_loc(entity, start_line, entity.get("end_line") or data.get("end_line"))
    return await _read_snippet_via_parser(grpc_pool, project_path, file_path, start_line, loc, max_lines)


@router.get(
    "/{project_id}/entity-context/{fqn:path}",
    response_model=EntityContextResponse,
)
async def get_entity_context(
    request: Request,
    project_id: str,
    fqn: str,
    snippet_lines: int | None = Query(None, ge=1, le=MAX_SNIPPET_LINES, description="Omit to read the full entity."),
    reader: Annotated[ReaderAt, Depends(reader_at)] = NOWHERE,
) -> dict[str, object]:
    """Get entity context: breadcrumb chain, smells, patterns, arch group."""
    rpc_request = GetEntityContextRequest(
        project_id=project_id, fqn=fqn, caller_user_id=request.state.user_id,
        branch=reader.branch, repo_id=reader.repo_id, base=reader.base,
    )
    return await _load_context(request.app.state.grpc_pool, rpc_request, snippet_lines or 0)


async def _load_context(
    grpc_pool: GRPCClientPool, request: GetEntityContextRequest, max_lines: int,
) -> dict[str, object]:
    try:
        graph_coro = grpc_pool.graph.get_entity_context(request)
        path_coro = _resolve_project_path(grpc_pool, request.project_id)
        resp, project = await asyncio.gather(graph_coro, path_coro)

        data = json.loads(resp.json_payload)
        source = await _read_source(grpc_pool, data, project, max_lines)
        data.update(source.fields())
        return data
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch entity context")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
