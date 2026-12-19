"""A REST file anchor reaches the context reader through the real graph."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_plugins.l1_structure.filesystem import scan_filesystem
from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
from api_gateway.routes.knowledge import create_knowledge
from api_gateway.schemas.knowledge import KnowledgeCreate
from api_gateway.writer_line import WriterLine
from graph_service.domain.branches import upsert_branch
from graph_service.domain.context import get_context_for_path
from graph_service.domain.visibility import ReaderLine
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from grpclib.testing import ChannelFor
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from pathlib import Path

    from testcontainers.community.neo4j import Neo4jContainer

PID = "d0c11111-1111-1111-1111-111111111111"
REPO = "d0c22222-2222-2222-2222-222222222222"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _scan(graph: Neo4jRepository, root: Path) -> None:
    (root / "docs").mkdir()
    for path in ("README.md", "docs/README.md", "CHANGES.rst", "app.py"):
        (root / path).write_text("Fixture.\n")
    for node in scan_filesystem(PID, root).nodes:
        await graph.upsert_node(node.label, node.fqn, {**node.properties, "project_id": PID})
    await upsert_branch(graph, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True)


async def _write(graph: GraphServiceStub, path: str, *, explicit: bool = True) -> dict[str, Any]:
    request = MagicMock()
    request.app.state.grpc_pool.graph = graph
    request.app.state.grpc_pool.rag = AsyncMock()
    request.state.user_id = "author"
    request.state.user_draft_mode = False
    request.state.writer_line = WriterLine()
    anchor = {"repo_id": REPO, "branch": "main"}
    if explicit:
        anchor["path"] = path
    body = KnowledgeCreate.model_validate({
        "title": "A fixture note",
        "content": "An opaque body." if explicit else f"About `{path}`.",
        "anchors": [anchor],
    })
    return await create_knowledge(request, PID, body)


async def test_rest_knowledge_reaches_the_file_it_documents(neo4j_container: Neo4jContainer, tmp_path: Path) -> None:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    graph = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings.neo4j_database", "neo4j"):
        try:
            await _scan(graph, tmp_path)
            async with ChannelFor([GraphServiceImpl(graph)]) as channel:
                stub = GraphServiceStub(channel)
                readme = await _write(stub, "README.md")
                changes = await _write(stub, "CHANGES.rst", explicit=False)
                code = await _write(stub, "app.py")
                missing = await _write(stub, "setup.py")

            line = ReaderLine(branch="main", repo_id=REPO)
            for path, entry in [("README.md", readme), ("CHANGES.rst", changes), ("app.py", code)]:
                assert entry["anchor_count"] == entry["linked_count"] == 1, entry
                context = await get_context_for_path(graph, PID, path, line=line, apply_branch_scope=True)
                assert [item["fqn"] for item in context["knowledge"]] == [entry["fqn"]]
            other = await get_context_for_path(graph, PID, "docs/README.md")
            assert other["entity_fqn"] and other["knowledge"] == []
            assert missing["anchor_count"] == 1 and missing["linked_count"] == 0
            assert missing["pattern_bindings"][0]["verdict"] == "no_match"
        finally:
            await graph.query("MATCH (n {project_id: $pid}) DETACH DELETE n", pid=PID)
            await graph.close()
