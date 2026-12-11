"""Tests for the export_project_knowledge MCP tool (T12.1).

Pins:
  * resolve_project is called with the user-supplied identifier;
  * gateway client receives the resolved UUID;
  * response is wrapped in the stable <export_bundle> + <summary>
    XML envelope with the canonical JSON bytes verbatim and the
    sanity-check counters echoed from the gateway headers;
  * filename surfaces in the summary so the assistant can suggest
    a save target.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _gateway_response(withheld: str = "none") -> dict[str, object]:
    return {
        "bundle_text": '{\n  "format_version": "1.1",\n  "conventions": []\n}\n',
        "byte_size": 48,
        "convention_count": 9,
        "knowledge_entry_count": 14,
        "withheld": withheld,
        "filename": "ai-council-knowledge-ai-council-12345678-20260526.json",
    }


@pytest.mark.asyncio
async def test_wraps_bundle_in_export_xml_envelope() -> None:
    from mcp_server.tools.export import export_project_knowledge

    mock_client = MagicMock()
    mock_client.export_project_knowledge = AsyncMock(
        return_value=_gateway_response(),
    )

    with (
        patch(
            "mcp_server.tools.export.resolve_project",
            new=AsyncMock(return_value="proj-uuid-1"),
        ),
        patch("mcp_server.tools.export.get_client", return_value=mock_client),
    ):
        result = await export_project_knowledge(project="ai-council")

    # Gateway client receives the resolved project UUID, not the human alias.
    mock_client.export_project_knowledge.assert_awaited_once_with("proj-uuid-1")

    # Envelope shape — stable for parsing.
    # Read off the shared constant so this cannot pin a stale version.
    from ai_council_shared.export import FORMAT_VERSION
    assert f'<export_bundle format="json" version="{FORMAT_VERSION}">' in result
    assert "</export_bundle>" in result
    assert "<summary>" in result
    assert "</summary>" in result

    # Bundle JSON appears verbatim inside the envelope.
    assert '"format_version": "1.1"' in result

    # Counts + filename echoed in the summary.
    assert "conventions=9" in result
    assert "knowledge_entries=14" in result
    assert "bytes=48" in result
    assert 'filename="ai-council-knowledge-ai-council-12345678-20260526.json"' in result


@pytest.mark.asyncio
async def test_handles_empty_filename_gracefully() -> None:
    """No Content-Disposition header → filename comes back blank;
    tool should still produce a valid envelope."""
    from mcp_server.tools.export import export_project_knowledge

    body = _gateway_response()
    body["filename"] = ""
    mock_client = MagicMock()
    mock_client.export_project_knowledge = AsyncMock(return_value=body)

    with (
        patch(
            "mcp_server.tools.export.resolve_project",
            new=AsyncMock(return_value="proj-uuid-1"),
        ),
        patch("mcp_server.tools.export.get_client", return_value=mock_client),
    ):
        result = await export_project_knowledge(project="ai-council")

    assert 'filename=""' in result


@pytest.mark.asyncio
async def test_the_summary_always_states_what_the_export_withheld() -> None:
    """A bundle is a PORTABLE copy, not the whole project.

    A portable export leaves out deleted entries and knowledge that lives only on
    unlanded branch work. Printed only when non-empty, the axis's absence would
    read to an agent as "the project has nothing else" — the same confusion
    between a quiet signal and an absent one the curation report avoids by listing
    every axis even when empty.
    """
    from mcp_server.tools.export import export_project_knowledge

    for withheld, expected in (
        ("none", "withheld=none"),
        (
            "convention_deleted_by_operator=2,knowledge_on_unlanded_branch=5",
            "withheld=convention_deleted_by_operator=2,"
            "knowledge_on_unlanded_branch=5",
        ),
        # An older gateway sends no header at all; the client reports that as a
        # third state rather than letting it read as "nothing withheld".
        ("unknown", "withheld=unknown"),
    ):
        mock_client = MagicMock()
        mock_client.export_project_knowledge = AsyncMock(
            return_value=_gateway_response(withheld=withheld),
        )
        with (
            patch(
                "mcp_server.tools.export.resolve_project",
                new=AsyncMock(return_value="proj-uuid-1"),
            ),
            patch("mcp_server.tools.export.get_client", return_value=mock_client),
        ):
            result = await export_project_knowledge(project="ai-council")
        assert expected in result
