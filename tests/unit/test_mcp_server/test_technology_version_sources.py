"""Technology version evidence survives the graph, gateway and MCP projections."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from xml.etree import ElementTree

from ai_council_plugins.l0_stack.detector import detect_technology_stack
from api_gateway.routes.technologies import get_technologies
from api_gateway.schemas.technologies import TechnologiesResponse
from graph_service.domain.technology import get_technologies as read_graph_stack
from mcp_server.tools.formatters import format_technology_stack
from starlette.requests import Request


async def test_mcp_renders_real_manifest_sources(tmp_path: Path):
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "tokio"\nversion = "1.54.1"\n')
    (tmp_path / "package.json").write_text('{"dependencies": {"react": "^18"}}')
    (tmp_path / "web").mkdir()
    (tmp_path / "web/package.json").write_text('{"dependencies": {"react": "^19"}}')

    nodes = detect_technology_stack(tmp_path, "p1").nodes
    rows = [node.properties for node in nodes if node.label == "Technology"]
    repo = AsyncMock()
    repo.query.return_value = rows
    graph_data = await read_graph_stack(repo, "p1")
    graph = SimpleNamespace(
        get_technologies=AsyncMock(return_value=SimpleNamespace(json_payload=json.dumps(graph_data))),
    )
    app = SimpleNamespace(state=SimpleNamespace(grpc_pool=SimpleNamespace(graph=graph)))
    response = TechnologiesResponse.model_validate(
        await get_technologies(Request({"type": "http", "app": app}), "p1"),
    )
    xml = ElementTree.fromstring(format_technology_stack(response.model_dump()))

    tokio = xml.find("./details/technology[@name='tokio']")
    assert tokio is not None
    assert tokio.get("version") == "1.54.1"
    assert tokio.get("version_kind") == "package_version"
    assert tokio.get("manifest_path") == "Cargo.toml"
    react = xml.find("./details/technology[@name='react']")
    assert react is not None
    assert react.get("version") is None
    assert react.get("version_kind") == "different_requirements"
    assert (react.get("manifest_path"), react.get("declaration")) == ("package.json", "^18")
    assert (react.get("other_manifest_path"), react.get("other_declaration")) == ("web/package.json", "^19")


def test_mcp_labels_version_from_earlier_analyses():
    xml = format_technology_stack({"technologies": [{
        "name": "tokio", "version": "1.5.0", "evidence": '{"path":"benches/Cargo.toml"}',
    }]})
    item = ElementTree.fromstring(xml).find("./details/technology")
    assert item is not None
    assert item.get("version") == "1.5.0"
    assert item.get("version_kind") == "legacy_manifest_match"
    assert item.get("manifest_path") == "benches/Cargo.toml"
