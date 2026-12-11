"""`CopyProjectDataBatch` and `DigestProjectDataBatch` (2026-10-28): the benchmark's exact copy of a project.

A class of its own, mixed into `servicer.GraphServiceImpl` rather than written in it: that class stands past
the size limits (`tests/size_ratchet_baseline.json`), and a new RPC does not make it longer. Thin, as every
handler there: the copy and the digest are `domain.project_copy`'s.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ai_council_proto.ai_council.graph.v1 import (
    CopyPhase,
    CopyProjectDataBatchRequest,
    CopyProjectDataBatchResponse,
    DigestProjectDataBatchRequest,
    DigestProjectDataBatchResponse,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.domain import project_copy

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

#: The halves of a copy a caller may name. UNSPECIFIED is absent on purpose: it is refused.
_COPY_PHASES: dict[CopyPhase, project_copy.CopyPhase] = {
    CopyPhase.NODES: "nodes",
    CopyPhase.EDGES: "edges",
}


class ProjectCopyRpcs:
    """The copy and its digest over the servicer's repository."""

    _repo: Neo4jRepository

    async def copy_project_data_batch(
        self, copy_project_data_batch_request: CopyProjectDataBatchRequest,
    ) -> CopyProjectDataBatchResponse:
        """One bounded batch of a project copy; the caller runs NODES to ``done``, then EDGES.

        No default phase, as no default purge scope: a call that does not say which half it does is not
        run. A source the copy cannot carry is FAILED_PRECONDITION — the data decides, not the caller's
        arguments.
        """
        req = copy_project_data_batch_request
        phase = _COPY_PHASES.get(req.phase)
        if phase is None:
            msg = ("copy_project_data_batch: the phase must be NODES or EDGES; a copy that does not say which "
                   "half it does is not run")
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, msg)
        page = project_copy.CopyPage(req.source_project_id, req.target_project_id, phase,
                                     after=req.after_fqn, batch_size=req.batch_size, rewrites=dict(req.rewrites))
        try:
            batch = await project_copy.copy_batch(self._repo, page)
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        except project_copy.CopyRefusedError as exc:
            raise GRPCError(GRPCStatus.FAILED_PRECONDITION, str(exc)) from exc
        logger.info("copy_project_data_batch: %s -> %s phase=%s read=%d written=%d done=%s",
                    page.source, page.target, phase, batch.read, batch.written, batch.done)
        return CopyProjectDataBatchResponse(read_count=batch.read, written_count=batch.written,
                                            next_after_fqn=batch.next_after, done=batch.done)

    async def digest_project_data_batch(
        self, digest_project_data_batch_request: DigestProjectDataBatchRequest,
    ) -> DigestProjectDataBatchResponse:
        """One page of a project's fingerprint; the caller sums the pages."""
        req = digest_project_data_batch_request
        try:
            page = await project_copy.digest_page(self._repo, req.project_id, project_copy.DigestAsk(
                after=req.after_fqn, batch_size=req.batch_size, placeholders=dict(req.placeholders),
                traces=tuple(req.traces)))
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        return DigestProjectDataBatchResponse(
            node_count=page.nodes, edge_count=page.edges,
            nodes_by_label=dict(page.nodes_by_label), edges_by_type=dict(page.edges_by_type),
            digest_sum=f"{page.total:064x}", next_after_fqn=page.next_after, done=page.done,
            traced_count=page.traced, traced_examples=page.traced_examples,
        )
