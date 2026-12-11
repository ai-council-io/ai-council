"""The RPC that answers which commits on a reader's line say they fix a defect (ADR-234 decision 5, DF-7.5).

A class of its own, mixed into `servicer.OrchestratorServiceImpl` rather than written in it: that class stands past
the size limits (`tests/size_ratchet_baseline.json`), and a new RPC does not make it longer — `HostCheckRpcs` is the
same shape.

**Never raises on what it found**, and that is the contract: a search that could not run comes back as
``unreadable_reason``, a project that could not be read as ``problem``, and each repository git could not answer
carries its own ``reason``. The reader is a defect listing, and a listing that loses its rows because a clone was
unreadable costs more than one line saying so. Only an unusable REQUEST is a gRPC error.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import uuid4

import grpclib
import grpclib.const
from ai_council_proto.ai_council.orchestrator.v1 import (
    DefectFixCommit,
    DefectFixRepository,
    FindDefectFixCommitsRequest,
    FindDefectFixCommitsResponse,
)
from ai_council_shared.defect_fix_commits import FIX_IDS_MAX, fix_commits_wait_seconds
from temporalio.client import Client

from orchestrator_service.config import settings
from orchestrator_service.failure_messages import activity_reason
from orchestrator_service.workflows.defect_fix_commits import FindDefectFixCommitsWorkflow

logger = logging.getLogger(__name__)


class DefectFixRpcs:
    """`FindDefectFixCommits`: one search of the project's clones, its answer returned whole."""

    _client: Client

    async def find_defect_fix_commits(
        self,
        find_defect_fix_commits_request: FindDefectFixCommitsRequest,
    ) -> FindDefectFixCommitsResponse:
        """Which commits on the reader's line say they fix one of the named defects (see the module docstring).

        The id is unique per call: two readers asking at once ask from two lines, and re-attaching one to the
        other's run would hand it an answer about another branch.
        """
        req = find_defect_fix_commits_request
        _refuse_unusable(req)
        if not req.defect_ids:
            return FindDefectFixCommitsResponse()
        workflow_id = f"defect-fix-commits-{uuid4().hex}"
        outcome = await self._search(req, workflow_id)
        if isinstance(outcome, str):
            return FindDefectFixCommitsResponse(unreadable_reason=outcome)
        logger.info(
            "FindDefectFixCommits: %d commit(s) for %d defect(s) (%s, branch=%s)",
            len(outcome.get("commits", ())), len(req.defect_ids), workflow_id, req.branch,
        )
        return response_of(outcome)

    async def _search(self, req: FindDefectFixCommitsRequest, workflow_id: str) -> dict[str, Any] | str:
        """The workflow's answer, or the sentence saying why the search could not run."""
        budget = fix_commits_wait_seconds()
        try:
            handle = await self._client.start_workflow(
                FindDefectFixCommitsWorkflow.run,
                args=[req.project_id, req.branch, req.base, list(req.defect_ids)],
                id=workflow_id,
                task_queue=settings.task_queue,
            )
            return await asyncio.wait_for(handle.result(), timeout=budget)
        except TimeoutError:
            logger.warning("FindDefectFixCommits outlived its %.0fs budget (%s)", budget, workflow_id)
            return f"the search of Council's clones outlived its {budget:.0f}s budget; nothing is known"
        except Exception as exc:  # noqa: BLE001 - every failure is one answer
            reason = activity_reason(exc)
            logger.warning("FindDefectFixCommits failed (%s): %s", workflow_id, reason, exc_info=True)
            return f"Council's clones could not be asked: {reason}"


def _refuse_unusable(req: FindDefectFixCommitsRequest) -> None:
    """INVALID_ARGUMENT for a request no search can answer: no project, or more ids than one search names."""
    if not req.project_id.strip():
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            "a search for fix commits is addressed by project; missing: project_id",
        )
    if len(req.defect_ids) > FIX_IDS_MAX:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"one search names at most {FIX_IDS_MAX} defects; {len(req.defect_ids)} were sent — ask in parts",
        )


def response_of(outcome: dict[str, Any]) -> FindDefectFixCommitsResponse:
    """Every key the activity sets, carried across — a mapper that forwarded only the commits would make "nothing
    was searched" read as "nothing fixes it"."""
    return FindDefectFixCommitsResponse(
        commits=[
            DefectFixCommit(
                repo_id=str(c.get("repo_id", "")), sha=str(c.get("sha", "")), subject=str(c.get("subject", "")),
                defect_ids=[str(i) for i in c.get("defect_ids", ())],
            )
            for c in outcome.get("commits", ())
        ],
        repositories=[
            DefectFixRepository(
                repo_id=str(r.get("repo_id", "")), repo_name=str(r.get("repo_name", "")),
                searched=str(r.get("searched", "")), shallow=bool(r.get("shallow", False)),
                reason=str(r.get("reason", "")),
            )
            for r in outcome.get("repositories", ())
        ],
        cut=bool(outcome.get("cut", False)),
        problem=str(outcome.get("problem", "")),
    )
