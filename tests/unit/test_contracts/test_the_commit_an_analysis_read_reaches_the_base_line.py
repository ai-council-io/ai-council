"""The commit an analysis read crosses every hop to the base line, and the answer crosses back (KR-66).

The orchestrator's activity and graph-service's RPC meet here with nothing faked between them: the
real activity builds the request, the real handler answers it, and only the database is a double —
one that applies the product's own statement to the base lines it holds, its row spelled from the
statement's ``RETURN``.

What it does NOT see: the statement run by a database
(``tests/integration/test_a_verdict_is_signed_with_the_commit_the_graph_describes_neo4j.py``), and
the wire between the two services — both sides use one generated message.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import re
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, RecordDescribedCommitsResponse
from ai_council_shared.grpc_client import deadline_for_budget
from graph_service.described_commit_rpcs import DescribedCommitRpcs
from graph_service.domain import described_commit as graph_rule
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from orchestrator_service.activities import described_commit as activity_module
from orchestrator_service.activities.described_commit import (
    DESCRIBED_COMMIT_TIMEOUT_SECONDS,
    record_described_commits,
)
from temporalio.testing import ActivityEnvironment

if TYPE_CHECKING:
    from collections.abc import Iterator

    from graph_service.repository import Neo4jRepository

PROJECT = "proj-1"
READ_API, READ_WEB = "a" * 40, "b" * 40


class _BaseLines:
    """Neo4j for `described_commit.RECORD_CYPHER`: the base lines the graph holds, by repository."""

    def __init__(self, *repo_ids: str) -> None:
        self.repo_ids = set(repo_ids)
        self.described: dict[tuple[str, str], str] = {}

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        assert cypher is graph_rule.RECORD_CYPHER, "the handler ran a statement this double does not hold"
        (column,) = re.findall(r"\bAS (\w+)", cypher.split("RETURN")[-1])
        held = {repo_id: sha for repo_id, sha in params["commits"].items() if repo_id in self.repo_ids}
        self.described.update({(params["project_id"], repo_id): sha for repo_id, sha in held.items()})
        return [{column: repo_id} for repo_id in held]


class _GraphService(DescribedCommitRpcs):
    def __init__(self, lines: _BaseLines) -> None:
        self._repo = cast("Neo4jRepository", lines)


@dataclasses.dataclass
class _Connection:
    opened: list[tuple[type, float | None]]
    closed: AsyncMock


@contextlib.contextmanager
def _graph_service_holding(lines: _BaseLines) -> Iterator[_Connection]:
    """graph-service's own handler where the activity opens its stub."""
    channel = MagicMock()
    opened: list[tuple[type, float | None]] = []

    def create(stub_cls: type, _host: str, *, timeout: float | None) -> tuple[_GraphService, MagicMock]:
        opened.append((stub_cls, timeout))
        return _GraphService(lines), channel

    with (
        patch.object(activity_module, "create_stub", side_effect=create),
        patch.object(activity_module, "close_channel_safely", AsyncMock()) as closed,
    ):
        yield _Connection(opened, closed)
    closed.assert_awaited_once_with(channel)


async def _the_analysis_ends(project_id: str, commits: dict[str, str]) -> dict[str, Any]:
    return await ActivityEnvironment().run(record_described_commits, project_id, commits)


class TestTheCommitReachesTheLine:
    async def test_each_base_line_takes_the_commit_its_repository_was_read_at(self) -> None:
        lines = _BaseLines("repo-api", "repo-web")

        with _graph_service_holding(lines):
            await _the_analysis_ends(PROJECT, {"repo-web": READ_WEB, "repo-api": READ_API})

        assert lines.described == {(PROJECT, "repo-api"): READ_API, (PROJECT, "repo-web"): READ_WEB}

    async def test_the_call_is_bounded_by_the_allowance_the_workflow_spends(self) -> None:
        with _graph_service_holding(_BaseLines("repo-api")) as connection:
            await _the_analysis_ends(PROJECT, {"repo-api": READ_API})

        assert connection.opened == [(GraphServiceStub, deadline_for_budget(DESCRIBED_COMMIT_TIMEOUT_SECONDS))]


class TestTheAnswerReachesTheWorkflow:
    async def test_it_names_what_was_recorded_and_the_repositories_with_no_base_line(self) -> None:
        with _graph_service_holding(_BaseLines("repo-api")):
            answer = await _the_analysis_ends(PROJECT, {"repo-api": READ_API, "repo-new": READ_WEB})

        assert answer == {"recorded_repo_ids": ["repo-api"], "without_base_line": ["repo-new"]}

    async def test_it_carries_every_field_of_the_reply(self) -> None:
        with _graph_service_holding(_BaseLines("repo-api")):
            answer = await _the_analysis_ends(PROJECT, {"repo-api": READ_API})

        assert set(answer) == {reply_field.name for reply_field in dataclasses.fields(RecordDescribedCommitsResponse)}

    async def test_a_repository_with_no_base_line_is_named_in_a_warning(self, caplog: pytest.LogCaptureFixture) -> None:
        with _graph_service_holding(_BaseLines("repo-api")), caplog.at_level(logging.WARNING, activity_module.__name__):
            await _the_analysis_ends(PROJECT, {"repo-api": READ_API, "repo-new": READ_WEB})

        (warning,) = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
        assert "repo-new" in warning
        assert PROJECT in warning
        assert "repo-api" not in warning

    async def test_nothing_is_warned_when_every_line_took_the_record(self, caplog: pytest.LogCaptureFixture) -> None:
        with _graph_service_holding(_BaseLines("repo-api")), caplog.at_level(logging.WARNING, activity_module.__name__):
            await _the_analysis_ends(PROJECT, {"repo-api": READ_API})

        assert [record for record in caplog.records if record.levelno >= logging.WARNING] == []


class TestARefusalOfTheGraph:
    async def test_it_fails_the_activity_and_the_channel_is_closed(self) -> None:
        lines = _BaseLines("repo-api")

        with _graph_service_holding(lines), pytest.raises(GRPCError) as refused:
            await _the_analysis_ends("", {"repo-api": READ_API})

        assert refused.value.status is GRPCStatus.INVALID_ARGUMENT
        assert lines.described == {}
