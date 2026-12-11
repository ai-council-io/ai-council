"""The RPC by which an analysis says which commit a repository's base-line nodes describe (KR-66).

A class of its own, mixed into `servicer.GraphServiceImpl`. Thin: what is written, and what a missing
base line means, is `domain.described_commit`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_proto.ai_council.graph.v1 import (
    RecordDescribedCommitsRequest,
    RecordDescribedCommitsResponse,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.domain import described_commit

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


class DescribedCommitRpcs:
    """`RecordDescribedCommits`."""

    _repo: Neo4jRepository

    async def record_described_commits(
        self, record_described_commits_request: RecordDescribedCommitsRequest,
    ) -> RecordDescribedCommitsResponse:
        request = record_described_commits_request
        if not request.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        if not request.commits or any(not c.repo_id or not c.sha for c in request.commits):
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "every commit names a repo_id and a sha")
        recorded, without_base_line = await described_commit.record_described_commits(
            self._repo, project_id=request.project_id, commits={c.repo_id: c.sha for c in request.commits},
        )
        return RecordDescribedCommitsResponse(recorded_repo_ids=recorded, without_base_line=without_base_line)
