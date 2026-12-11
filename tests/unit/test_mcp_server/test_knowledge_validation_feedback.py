"""What the model is told when a knowledge body is repaired or refused (ADR-054).

The whole point of validating on write is the sentence the agent reads back. If
the rejection arrives as ``Client error '400 Bad Request' for url '…'``, the
agent has learned nothing and will store the same broken diagram again — the
validation was work done for nobody.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx
import pytest
from mcp_server.tools.knowledge_tool import store_knowledge, update_knowledge

from tests.unit.gateway_double import gateway_double

REPORT = (
    "Mermaid syntax error — the entry was NOT stored.\n\n"
    "  line 46, column 24:\n"
    '    HC["gates on \\"UP\\""]\n'
    "  Cause: A quoted string ends where it was not expected.\n"
)


def _gateway_with_no_branches(**answers: object) -> AsyncMock:
    """A gateway answering for a project that has NO branches — both questions.

    The write path asks two, in this order:

        get_session_branch(project_id, session_id)   what the tree last reported
        list_branches(project_id)                    does the project have any at all

    Stubbing only the second left the first handing ``_observed_branch`` a truthy
    coroutine, which it stringifies into a branch NAME:

        get_session_branch unstubbed   branch = '<coroutine object AsyncMockMixin
                                                  ._execute_mock_call at 0x...>'
        stubbed as the gateway answers branch = ''

    So these tests ran the "branch is known" road, the opposite of the one they
    are written for. The refusal now comes from :func:`gateway_double` rather than
    from this docstring — three copies of a warning like it in one file is what
    produced the half-treatment in the first place.
    """
    return gateway_double(
        get_session_branch={"branch": "", "candidates": []},
        list_branches={"branches": []},
        **answers,
    )


def _rejecting_client() -> AsyncMock:
    """A gateway that refuses the write the way api-gateway really does."""
    request = httpx.Request("POST", "http://gw/api/v1/projects/p/knowledge")
    response = httpx.Response(
        400,
        json={"detail": {"error": "bad_request", "message": REPORT}},
        request=request,
    )
    error = httpx.HTTPStatusError("Client error '400 Bad Request'", request=request, response=response)

    return _gateway_with_no_branches(
        create_knowledge=error, update_knowledge=error,
    )


def _repairing_client() -> AsyncMock:
    return _gateway_with_no_branches(
        create_knowledge={
            "fqn": "p::knowledge/diagram/1",
            "linked_count": 2,
            "validation_state": "fixed",
            "fixes": [
                {"rule": "bare-comment",
                 "message": "Removed 1 empty '%%' comment line."},
                {"rule": "backslash-quote",
                 "message": "Replaced 2 escaped quotes with #quot;."},
            ],
        },
        find_similar_knowledge={"results": []},
    )


def _unvalidated_client() -> AsyncMock:
    return _gateway_with_no_branches(
        create_knowledge={
            "fqn": "p::knowledge/diagram/1",
            "linked_count": 0,
            "validation_state": "unvalidated",
            "fixes": [],
        },
        find_similar_knowledge={"results": []},
    )


def _patched(client: AsyncMock):  # noqa: ANN202
    return (
        patch(
            "mcp_server.tools.knowledge_tool.resolve_project",
            new=AsyncMock(return_value="pid"),
        ),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
    )


@pytest.mark.asyncio
async def test_a_rejected_diagram_reaches_the_model_as_a_readable_report() -> None:
    p1, p2 = _patched(_rejecting_client())
    with p1, p2:
        out = await store_knowledge(
            title="Flow", content="flowchart TB\n  A[", project="p", format="mermaid",
        )

    assert "<knowledge_error>" in out
    assert "line 46, column 24" in out
    assert "A quoted string ends" in out
    # The opaque httpx string must not be what the model sees.
    assert "Client error" not in out


@pytest.mark.asyncio
async def test_the_same_report_reaches_the_model_from_update_knowledge() -> None:
    p1, p2 = _patched(_rejecting_client())
    with p1, p2:
        out = await update_knowledge(
            fqn="p::knowledge/diagram/1", project="p", content="flowchart TB\n  A[",
        )

    assert "<knowledge_error>" in out
    assert "line 46" in out


@pytest.mark.asyncio
async def test_an_auto_repair_is_reported_so_the_next_write_needs_no_repair() -> None:
    p1, p2 = _patched(_repairing_client())
    with p1, p2:
        out = await store_knowledge(
            title="Flow", content="%%\nflowchart TB", project="p", format="mermaid",
        )

    assert "<knowledge_stored" in out
    assert "auto_repaired" in out
    assert "Removed 1 empty '%%' comment line." in out
    assert "#quot;" in out


@pytest.mark.asyncio
async def test_a_body_stored_without_being_checked_says_so() -> None:
    """Silence here would be the fail-open we are specifically avoiding."""
    p1, p2 = _patched(_unvalidated_client())
    with p1, p2:
        out = await store_knowledge(
            title="Flow", content="flowchart TB\n  A --> B", project="p", format="mermaid",
        )

    assert "validation_warning" in out
    assert "WITHOUT being checked" in out
