"""Tests for ``dispatch_create_mr`` (T8.4).

Mirror of ``test_fetch_branch_protection.py`` — thin wrapper over the
forge-service ``CreateMR`` RPC that returns a small dataclass and folds
gRPC + transport failures into a single ``CreateMrDispatchError`` so
the upstream rag-service handler has one thing to catch.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    CreateMrRequest,
    CreateMrResponse,
    ForgeMergeRequest,
    ForgeMrState,
)
from grpclib import GRPCError, Status
from rag_service.dispatch_create_mr import (
    CreateMrDispatchError,
    CreateMrResult,
    ForgeStubFactory,
    dispatch_create_mr,
)


@dataclass
class _Captured:
    last_request: CreateMrRequest | None = None


class _StubStub:
    """Minimal stand-in for ``ForgeServiceStub.create_mr``."""

    def __init__(
        self,
        *,
        mr: ForgeMergeRequest | None = None,
        raises: BaseException | None = None,
    ) -> None:
        self._mr = mr or ForgeMergeRequest(
            provider_mr_id="42",
            number=42,
            title="feat(scope): hello",
            description="body",
            source_branch="feat-foo",
            target_branch="main",
            state=ForgeMrState.OPEN,
            web_url="https://gitlab.example.com/acme/alpha/-/merge_requests/42",
            created_at=Timestamp(seconds=1_700_000_000),
            updated_at=Timestamp(seconds=1_700_000_000),
        )
        self._raises = raises
        self.captured = _Captured()

    async def create_mr(self, request: CreateMrRequest) -> CreateMrResponse:
        self.captured.last_request = request
        if self._raises is not None:
            raise self._raises
        return CreateMrResponse(mr=self._mr)


def _factory(stub: _StubStub) -> ForgeStubFactory:
    return cast(ForgeStubFactory, lambda: stub)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_result_on_success() -> None:
    stub = _StubStub(
        mr=ForgeMergeRequest(
            provider_mr_id="123",
            number=123,
            title="feat: foo",
            description="body",
            source_branch="feat-foo",
            target_branch="develop",
            state=ForgeMrState.OPEN,
            web_url="https://github.com/acme/alpha/pull/123",
            created_at=Timestamp(seconds=1),
            updated_at=Timestamp(seconds=1),
        ),
    )

    result = await dispatch_create_mr(
        user_id="u-1",
        provider="github",
        provider_repo_id="acme/alpha",
        source_branch="feat-foo",
        target_branch="develop",
        title="feat: foo",
        description="body",
        forge_stub_factory=_factory(stub),
    )

    assert isinstance(result, CreateMrResult)
    assert result.provider_mr_id == "123"
    assert result.number == 123
    assert result.web_url == "https://github.com/acme/alpha/pull/123"
    assert result.mr_state == "open"
    assert result.source_branch == "feat-foo"
    assert result.target_branch == "develop"


@pytest.mark.asyncio
async def test_threads_all_seven_fields_through() -> None:
    stub = _StubStub()
    await dispatch_create_mr(
        user_id="u-1",
        provider="gitlab",
        provider_repo_id="42",
        source_branch="feat-foo",
        target_branch="main",
        title="feat: bar",
        description="why",
        forge_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    assert req.user_id == "u-1"
    assert req.provider == "gitlab"
    assert req.provider_repo_id == "42"
    assert req.source_branch == "feat-foo"
    assert req.target_branch == "main"
    assert req.title == "feat: bar"
    assert req.description == "why"


@pytest.mark.asyncio
async def test_empty_description_passes_through() -> None:
    stub = _StubStub()
    await dispatch_create_mr(
        user_id="u-1",
        provider="github",
        provider_repo_id="acme/alpha",
        source_branch="feat-foo",
        target_branch="main",
        title="feat: bar",
        description="",
        forge_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    assert req.description == ""


# ---------------------------------------------------------------------------
# State decoding (enum → string)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enum_value", "expected"),
    [
        (ForgeMrState.OPEN, "open"),
        (ForgeMrState.MERGED, "merged"),
        (ForgeMrState.CLOSED, "closed"),
        (ForgeMrState.LOCKED, "locked"),
    ],
)
async def test_state_enum_decodes_to_lowercase_string(
    enum_value: ForgeMrState, expected: str,
) -> None:
    """Forge MR state enum is decoded to the canonical lowercase string
    used by ``Task.mr_state`` (matches ``state-service.SetTaskMR``
    vocabulary). UNSPECIFIED is never expected after a successful
    create — surfaces as fallback ``"open"`` since that's the only
    valid post-create state on every forge."""
    stub = _StubStub(
        mr=ForgeMergeRequest(
            provider_mr_id="1",
            number=1,
            title="t",
            description="",
            source_branch="s",
            target_branch="t",
            state=enum_value,
            web_url="https://x",
        ),
    )
    result = await dispatch_create_mr(
        user_id="u-1",
        provider="github",
        provider_repo_id="acme/alpha",
        source_branch="feat-foo",
        target_branch="main",
        title="t",
        description="",
        forge_stub_factory=_factory(stub),
    )
    assert result.mr_state == expected


@pytest.mark.asyncio
async def test_state_unspecified_falls_back_to_open() -> None:
    """A forge that returns UNSPECIFIED on a successful create is
    ill-formed; we coerce to ``"open"`` because a freshly-created MR
    is always open and the operator gets a usable badge regardless."""
    stub = _StubStub(
        mr=ForgeMergeRequest(
            provider_mr_id="1",
            number=1,
            title="t",
            description="",
            source_branch="s",
            target_branch="t",
            state=ForgeMrState.UNSPECIFIED,
            web_url="https://x",
        ),
    )
    result = await dispatch_create_mr(
        user_id="u-1",
        provider="github",
        provider_repo_id="acme/alpha",
        source_branch="feat-foo",
        target_branch="main",
        title="t",
        description="",
        forge_stub_factory=_factory(stub),
    )
    assert result.mr_state == "open"


# ---------------------------------------------------------------------------
# Failure modes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_grpc_error_collapses_to_dispatch_error() -> None:
    stub = _StubStub(raises=GRPCError(Status.UNAVAILABLE, "forge offline"))
    with pytest.raises(CreateMrDispatchError) as excinfo:
        await dispatch_create_mr(
            user_id="u-1",
            provider="github",
            provider_repo_id="acme/alpha",
            source_branch="feat-foo",
            target_branch="main",
            title="t",
            description="",
            forge_stub_factory=_factory(stub),
        )
    assert "UNAVAILABLE" in str(excinfo.value)
    assert "forge offline" in str(excinfo.value)


@pytest.mark.asyncio
async def test_transport_exception_collapses_to_dispatch_error() -> None:
    stub = _StubStub(raises=RuntimeError("connection reset"))
    with pytest.raises(CreateMrDispatchError) as excinfo:
        await dispatch_create_mr(
            user_id="u-1",
            provider="github",
            provider_repo_id="acme/alpha",
            source_branch="feat-foo",
            target_branch="main",
            title="t",
            description="",
            forge_stub_factory=_factory(stub),
        )
    assert "connection reset" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Fail-fast validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "missing_field",
    [
        "user_id",
        "provider",
        "provider_repo_id",
        "source_branch",
        "target_branch",
        "title",
    ],
)
async def test_validation_rejects_empty_required_fields(
    missing_field: str,
) -> None:
    """Each required field surfaces as ``ValueError`` before the stub
    is contacted. ``description`` is optional — empty allowed."""
    args: dict[str, str] = {
        "user_id": "u-1",
        "provider": "github",
        "provider_repo_id": "acme/alpha",
        "source_branch": "feat-foo",
        "target_branch": "main",
        "title": "t",
        "description": "",
    }
    args[missing_field] = ""
    stub = _StubStub()
    with pytest.raises(ValueError):
        await dispatch_create_mr(
            **args,
            forge_stub_factory=_factory(stub),
        )
    assert stub.captured.last_request is None
