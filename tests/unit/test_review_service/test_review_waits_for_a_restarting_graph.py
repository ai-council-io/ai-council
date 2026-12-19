"""The direct review-service graph RPC survives a peer that starts listening late."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathsRequest,
    DomainJsonResponse,
    GraphServiceBase,
    GraphServiceStub,
)
from ai_council_shared.grpc_client import create_stub
from graph_service.domain.conventions import pack_rules_by_path
from grpclib.server import Server
from review_service import main
from review_service.rules_reader import ReviewRuleSetReader

from tests.free_port import bound_unlistening_socket


class _Graph(GraphServiceBase):
    def __init__(self) -> None:
        self.requests: list[ConventionsForPathsRequest] = []

    async def get_conventions_for_paths(
        self,
        conventions_for_paths_request: ConventionsForPathsRequest,
    ) -> DomainJsonResponse:
        self.requests.append(conventions_for_paths_request)
        paths = {path: [] for path in conventions_for_paths_request.file_paths}
        return DomainJsonResponse(json_payload=json.dumps(pack_rules_by_path(paths)))


@pytest.mark.asyncio
async def test_review_reads_rules_after_graph_starts_listening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _Graph()
    server = Server([graph])
    with bound_unlistening_socket() as sock:
        monkeypatch.setattr(main.settings, "graph_service_host", "127.0.0.1")
        monkeypatch.setattr(main.settings, "graph_service_port", sock.getsockname()[1])
        monkeypatch.setattr(main, "setup_tracing", Mock())
        monkeypatch.setattr(main, "serve_http", AsyncMock())
        catalog = Mock(return_value=Mock(run=AsyncMock()))
        monkeypatch.setattr(main, "TemporalModelCatalog", catalog)
        build = Mock(return_value=Mock())
        monkeypatch.setattr(main, "build_servicer", build)
        listening = False

        async def read_rules(_services: list[object], *, port: int) -> None:
            nonlocal listening
            stub: GraphServiceStub = build.call_args.args[0]
            reader = ReviewRuleSetReader(stub)
            task = asyncio.create_task(
                reader.rules_for(
                    project_id="project",
                    repo_id="repo",
                    branch="stable",
                    paths=["probe.py"],
                )
            )
            try:
                # Until the server starts, the bound socket reserves the port and refuses connects.
                await asyncio.wait({task}, timeout=0.1)
                await server.start(sock=sock)
                listening = True
                answers = await asyncio.wait_for(task, timeout=2)
                assert answers["probe.py"].readable, answers["probe.py"].reason
                assert len(graph.requests) == 1
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        monkeypatch.setattr(main, "serve_grpc", AsyncMock(side_effect=read_rules))
        try:
            await main.main()
        finally:
            if listening:
                server.close()
                await server.wait_closed()


@pytest.mark.asyncio
async def test_a_persistently_refusing_peer_gets_one_wait_window() -> None:
    with bound_unlistening_socket() as sock:
        stub, channel = create_stub(
            GraphServiceStub,
            f"127.0.0.1:{sock.getsockname()[1]}",
            peer_wait_s=0.5,
        )
        request = ConventionsForPathsRequest()
        try:
            first = asyncio.create_task(stub.get_conventions_for_paths(request))
            second = asyncio.create_task(stub.get_conventions_for_paths(request))
            try:
                # Both calls must still be waiting while the peer's window is open.
                done, _ = await asyncio.wait({first, second}, timeout=0.05)
                assert not done
                with pytest.raises(ConnectionRefusedError):
                    await asyncio.wait_for(first, timeout=1)
                # A subsequent refusal must not start another half-second window.
                with pytest.raises(ConnectionRefusedError):
                    await asyncio.wait_for(second, timeout=0.2)
            finally:
                first.cancel()
                second.cancel()
                await asyncio.gather(first, second, return_exceptions=True)
        finally:
            channel.close()


@pytest.mark.asyncio
async def test_rpc_deadline_still_bounds_the_connection_wait() -> None:
    with bound_unlistening_socket() as sock:
        stub, channel = create_stub(
            GraphServiceStub,
            f"127.0.0.1:{sock.getsockname()[1]}",
            peer_wait_s=1.0,
        )
        try:
            with pytest.raises(TimeoutError, match="Deadline exceeded"):
                await stub.get_conventions_for_paths(ConventionsForPathsRequest(), timeout=0.05)
        finally:
            channel.close()
