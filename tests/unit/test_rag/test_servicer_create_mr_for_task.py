"""Tests for ``RagServiceImpl.create_mr_for_task`` (T8.4).

Mirror of ``test_servicer_push_for_task.py``.  The handler is a thin
bridge between the ``CreateMrForTaskRequest`` proto envelope and the
``create_mr_for_task`` glue.  Its only real responsibility is
**exception → gRPC status mapping**:

| Glue exception            | gRPC status      |
|---|---|
| MRAlreadyExistsError      | ALREADY_EXISTS   |  (T8.5.followup-b)
| ValueError                | INVALID_ARGUMENT |
| CreateMrDispatchError     | UNAVAILABLE      |
| RuntimeError (catchall)   | INTERNAL         |
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.rag.v1 import CreateMrForTaskRequest
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from rag_service.create_mr_for_task import MRAlreadyExistsError
from rag_service.dispatch_create_mr import CreateMrDispatchError, CreateMrResult
from rag_service.servicer import RagServiceImpl


def _make_servicer(glue: Any) -> RagServiceImpl:
    return RagServiceImpl(
        inner=MagicMock(),
        create_mr_glue=glue,
    )


def _request(
    *,
    user_id: str = "u-1",
    project_id: str = "p-1",
    task_id: str = "t-1",
    provider: str = "github",
    provider_repo_id: str = "acme/alpha",
    source_branch: str = "feat-foo",
    target_branch: str = "main",
    title: str = "feat: foo",
    description: str = "body",
) -> CreateMrForTaskRequest:
    return CreateMrForTaskRequest(
        user_id=user_id,
        project_id=project_id,
        task_id=task_id,
        provider=provider,
        provider_repo_id=provider_repo_id,
        source_branch=source_branch,
        target_branch=target_branch,
        title=title,
        description=description,
    )


def _ok_result() -> CreateMrResult:
    return CreateMrResult(
        provider_mr_id="42",
        number=42,
        web_url="https://gitlab.example.com/x/y/-/merge_requests/42",
        mr_state="open",
        source_branch="feat-foo",
        target_branch="main",
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_mr_metadata_from_glue() -> None:
    glue = AsyncMock(return_value=_ok_result())
    servicer = _make_servicer(glue)

    out = await servicer.create_mr_for_task(_request())

    assert out.provider_mr_id == "42"
    assert out.number == 42
    assert out.web_url == "https://gitlab.example.com/x/y/-/merge_requests/42"
    assert out.mr_state == "open"
    assert out.source_branch == "feat-foo"
    assert out.target_branch == "main"

    # Glue called with all kwargs threaded through
    glue.assert_awaited_once()
    assert glue.await_args is not None
    kw = glue.await_args.kwargs
    assert kw["user_id"] == "u-1"
    assert kw["project_id"] == "p-1"
    assert kw["task_id"] == "t-1"
    assert kw["provider"] == "github"
    assert kw["provider_repo_id"] == "acme/alpha"
    assert kw["source_branch"] == "feat-foo"
    assert kw["target_branch"] == "main"
    assert kw["title"] == "feat: foo"
    assert kw["description"] == "body"


# ---------------------------------------------------------------------------
# Exception → status mapping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_value_error_maps_to_invalid_argument() -> None:
    glue = AsyncMock(side_effect=ValueError("title is required"))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.create_mr_for_task(_request(title=""))

    assert excinfo.value.status == GRPCStatus.INVALID_ARGUMENT
    assert "title is required" in (excinfo.value.message or "")


@pytest.mark.asyncio
async def test_dispatch_error_maps_to_unavailable() -> None:
    glue = AsyncMock(
        side_effect=CreateMrDispatchError(
            "forge-service CreateMR failed (UNAVAILABLE): forge offline",
        ),
    )
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.create_mr_for_task(_request())

    assert excinfo.value.status == GRPCStatus.UNAVAILABLE
    assert "UNAVAILABLE" in (excinfo.value.message or "")
    assert "forge offline" in (excinfo.value.message or "")


@pytest.mark.asyncio
async def test_unexpected_exception_maps_to_internal() -> None:
    glue = AsyncMock(side_effect=RuntimeError("boom"))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.create_mr_for_task(_request())

    assert excinfo.value.status == GRPCStatus.INTERNAL
    assert "boom" in (excinfo.value.message or "")


@pytest.mark.asyncio
async def test_already_exists_maps_to_already_exists() -> None:
    """T8.5.followup-b: when the step-0 pre-check finds an existing MR,
    the glue raises ``MRAlreadyExistsError``. The servicer must map it
    to gRPC ``ALREADY_EXISTS`` (api-gateway → 409). The detail message
    must embed the existing MR's identity so the UI can render a
    "view MR" affordance without an extra fetch."""
    glue = AsyncMock(side_effect=MRAlreadyExistsError(
        task_id="t-1",
        provider_mr_id="42",
        mr_web_url="https://gitlab.example.com/x/y/-/merge_requests/42",
    ))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.create_mr_for_task(_request())

    assert excinfo.value.status == GRPCStatus.ALREADY_EXISTS
    msg = excinfo.value.message or ""
    # Identity embedded so the UI doesn't need a second fetch.
    assert "MR !42" in msg
    assert "/merge_requests/42" in msg


@pytest.mark.asyncio
async def test_already_exists_with_empty_web_url_still_maps_cleanly() -> None:
    """Defensive: when the task row carries an mr_provider_id but no
    web_url (sweep wrote the id before URL stamping), the mapping path
    still works — message just lacks a clickable URL."""
    glue = AsyncMock(side_effect=MRAlreadyExistsError(
        task_id="t-1",
        provider_mr_id="7",
        mr_web_url="",
    ))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.create_mr_for_task(_request())

    assert excinfo.value.status == GRPCStatus.ALREADY_EXISTS
    msg = excinfo.value.message or ""
    assert "MR !7" in msg
    assert "no url stored" in msg


@pytest.mark.asyncio
async def test_grpc_error_from_step_zero_propagates_verbatim() -> None:
    """T8.5.followup-b correctness fix: a ``GRPCError`` raised by
    state-service ``GetTask`` (NOT_FOUND for a stale task row,
    UNAVAILABLE for a state-service outage) must propagate verbatim
    through the servicer — collapsing it to INTERNAL/500 would lose
    the ability to distinguish "stale row" from "infrastructure
    outage" at the api-gateway boundary."""
    not_found = GRPCError(GRPCStatus.NOT_FOUND, "task t-1 not found")
    glue = AsyncMock(side_effect=not_found)
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.create_mr_for_task(_request())

    # Status code AND message preserved end-to-end.
    assert excinfo.value.status == GRPCStatus.NOT_FOUND
    assert "not found" in (excinfo.value.message or "")


@pytest.mark.asyncio
async def test_grpc_error_unavailable_from_step_zero_propagates() -> None:
    """Same invariant as NOT_FOUND but for state-service UNAVAILABLE —
    pin both branches so a future refactor that re-orders the except
    handlers breaks loud instead of silently downgrading to 500."""
    unavailable = GRPCError(GRPCStatus.UNAVAILABLE, "state-service down")
    glue = AsyncMock(side_effect=unavailable)
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.create_mr_for_task(_request())

    assert excinfo.value.status == GRPCStatus.UNAVAILABLE
    assert "state-service down" in (excinfo.value.message or "")
