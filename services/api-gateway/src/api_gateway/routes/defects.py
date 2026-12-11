"""The defect register's reads (ADR-234): its counts and rows (DF-7.7) and the commits that say they fix a defect
(DF-7.5).

Thin: one RPC each, forwarded. graph-service selects and counts the register (`GetDefectRegister`); the orchestrator
computes which commits say they fix a defect from Council's clones (`FindDefectFixCommits`); nothing about either
answer is decided here.
"""

from __future__ import annotations

from typing import Annotated, Any

from ai_council_proto.ai_council.graph.v1 import DefectRegisterRequest
from ai_council_proto.ai_council.orchestrator.v1 import FindDefectFixCommitsRequest, FindDefectFixCommitsResponse
from ai_council_shared.defect_fix_commits import fix_commits_wait_seconds
from ai_council_shared.grpc_client import deadline_for_budget
from fastapi import APIRouter, Depends, Query, Request
from grpclib import GRPCError
from pydantic import BaseModel, Field

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.grpc_retry import graph_json_read
from api_gateway.reader_at import NOWHERE, ReaderAt, reader_at

router = APIRouter(prefix="/api/v1/projects", tags=["defects"])


class DefectCounts(BaseModel):
    """graph-service's counts: every entry tagged defect, by status (with ``none`` and ``several``), and the open
    and in-progress ones by severity."""

    total: int = 0
    by_status: dict[str, int] = Field(default_factory=dict)
    open_by_severity: dict[str, int] = Field(default_factory=dict)


class DefectRow(BaseModel):
    """One entry of the register, as much of it as the register reads."""

    fqn: str
    title: str = ""
    tags: list[str] = Field(default_factory=list)
    created_at: str | None = None
    #: When the text the reader sees was last written — the head's last write, or the revision's creation.
    updated_at: str | None = None


class DefectRegisterResponse(BaseModel):
    """The counts always; ``rows`` only when asked — ``null`` says they were not asked, not that there are none."""

    counts: DefectCounts
    rows: list[DefectRow] | None = None


@router.get("/{project_id}/defects", response_model=DefectRegisterResponse)
async def get_defect_register(
    project_id: str,
    request: Request,
    rows: bool = Query(False, description="Also return each entry's fqn, title, tags, created_at and updated_at."),
    task_id: str = "",
    reader: Annotated[ReaderAt, Depends(reader_at)] = NOWHERE,
) -> dict[str, Any]:
    """The defect register on the reader's line: counts from every entry tagged defect, rows when asked.

    ``reader`` is where the reader stands, as the knowledge listing takes it (`ReaderAt`); `list_defects`, the
    project tile and the Defects page read the same answer.
    """
    return await graph_json_read(
        lambda: request.app.state.grpc_pool.graph.get_defect_register(
            DefectRegisterRequest(
                project_id=project_id, caller_user_id=request.state.user_id, branch=reader.branch,
                repo_id=reader.repo_id, task_id=task_id, base=reader.base, rows=rows,
            ),
        ),
        what="Defect register",
    )


class FixCommit(BaseModel):
    """One commit whose message says it fixes at least one of the defects asked about."""

    repo_id: str
    sha: str
    subject: str
    defect_ids: list[str] = Field(default_factory=list)


class FixRepository(BaseModel):
    """What was searched in one repository, or why nothing was (an empty ``reason`` means git answered)."""

    repo_id: str
    repo_name: str
    searched: str = ""
    shallow: bool = False
    reason: str = ""


class FixCommitsResponse(BaseModel):
    """The orchestrator's answer, every key it sets."""

    commits: list[FixCommit] = Field(default_factory=list)
    repositories: list[FixRepository] = Field(default_factory=list)
    cut: bool = False
    problem: str = ""
    unreadable_reason: str = ""


@router.get("/{project_id}/defects/fix-commits", response_model=FixCommitsResponse)
async def find_defect_fix_commits(
    project_id: str,
    request: Request,
    ids: str = Query("", description="Comma-separated short ids of the defects to look for."),
    branch: str = Query("", description="The reader's measured branch; '*' reads every branch."),
    base: str = Query("", description="The reader's merge-base with the default branch, measured by its hook."),
) -> FixCommitsResponse:
    """Which commits on the reader's line say they fix one of the named defects — computed from git, never stored.

    Not retried: a repeat runs the search again, and the answer is never a failure — the orchestrator reports what
    it could not read as reasons. The transport deadline is derived from the same budget the orchestrator waits on.
    """
    proto_request = FindDefectFixCommitsRequest(
        project_id=project_id, branch=branch, base=base,
        defect_ids=[i.strip() for i in ids.split(",") if i.strip()],
    )
    try:
        response = await request.app.state.grpc_pool.orchestrator.find_defect_fix_commits(
            proto_request, timeout=deadline_for_budget(fix_commits_wait_seconds()),
        )
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    return _answer(response)


def _answer(response: FindDefectFixCommitsResponse) -> FixCommitsResponse:
    """Every field of the RPC's answer, carried across."""
    return FixCommitsResponse(
        commits=[
            FixCommit(repo_id=c.repo_id, sha=c.sha, subject=c.subject, defect_ids=list(c.defect_ids))
            for c in response.commits
        ],
        repositories=[
            FixRepository(
                repo_id=r.repo_id, repo_name=r.repo_name, searched=r.searched, shallow=r.shallow, reason=r.reason,
            )
            for r in response.repositories
        ],
        cut=response.cut,
        problem=response.problem,
        unreadable_reason=response.unreadable_reason,
    )
