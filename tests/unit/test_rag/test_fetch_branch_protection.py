"""Tests for ``fetch_branch_protection`` (T8.3.4.b.2.a, ADR-024 §4).

Thin wrapper over forge-service ``GetBranchProtection`` (T8.3.3) with
**no caching** on the security-critical push-policy path.  Tests pin:

* the proto request shape (all 4 fields threaded verbatim);
* the unprotected-as-data invariant (``protected=False`` is NOT an
  error — it propagates);
* failure-mode collapse into a single ``BranchProtectionFetchError``;
* fail-fast validation (each empty required field raises
  ``ValueError`` before the stub is contacted).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import pytest
from ai_council_proto.ai_council.forge.v1 import (
    ForgeBranchProtection,
    GetBranchProtectionRequest,
    GetBranchProtectionResponse,
)
from grpclib import GRPCError, Status
from rag_service.fetch_branch_protection import (
    BranchProtectionFetchError,
    ForgeStubFactory,
    fetch_branch_protection,
)


@dataclass
class _Captured:
    last_request: GetBranchProtectionRequest | None = None


class _StubStub:
    """Minimal stand-in for ``ForgeServiceStub.get_branch_protection``."""

    def __init__(
        self,
        *,
        protection: ForgeBranchProtection | None = None,
        raises: BaseException | None = None,
    ) -> None:
        self._protection = protection or ForgeBranchProtection(protected=False)
        self._raises = raises
        self.captured = _Captured()

    async def get_branch_protection(
        self, request: GetBranchProtectionRequest,
    ) -> GetBranchProtectionResponse:
        self.captured.last_request = request
        if self._raises is not None:
            raise self._raises
        return GetBranchProtectionResponse(protection=self._protection)


def _factory(stub: _StubStub) -> ForgeStubFactory:
    """Wrap a stub in a factory matching the helper's Protocol seam."""
    return cast(ForgeStubFactory, lambda: stub)


# ---------------------------------------------------------------------------
# Happy paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_protection_verbatim_on_success() -> None:
    """The helper does NOT translate or transform the protection
    payload — that's the evaluator's (T8.3.4.a) job.  All six fields
    must round-trip unchanged."""
    expected = ForgeBranchProtection(
        protected=True,
        required_approvals=2,
        allowed_pushers=["user:alice", "team:core"],
        required_status_checks=["ci/build"],
        allows_force_push=True,
        force_push_allowed_users=["user:bob"],
    )
    stub = _StubStub(protection=expected)

    result = await fetch_branch_protection(
        user_id="u-1", provider="github",
        provider_repo_id="acme/alpha", branch="main",
        forge_stub_factory=_factory(stub),
    )

    assert result == expected


@pytest.mark.asyncio
async def test_unprotected_branch_is_not_an_error() -> None:
    """Forge returning ``ForgeBranchProtection(protected=False)`` is
    valid data per T8.3.3 — must propagate without raising so the
    evaluator can short-circuit to allow."""
    stub = _StubStub(protection=ForgeBranchProtection(protected=False))

    result = await fetch_branch_protection(
        user_id="u-1", provider="github",
        provider_repo_id="acme/alpha", branch="main",
        forge_stub_factory=_factory(stub),
    )

    assert result == ForgeBranchProtection(protected=False)


@pytest.mark.asyncio
async def test_request_threads_all_four_fields() -> None:
    """The forge-service servicer requires all four request fields;
    the helper passes them through verbatim (no defaulting, no
    rewriting)."""
    stub = _StubStub()

    await fetch_branch_protection(
        user_id="u-1", provider="gitlab",
        provider_repo_id="42", branch="release/2026.04",
        forge_stub_factory=_factory(stub),
    )

    assert stub.captured.last_request is not None
    request = stub.captured.last_request
    assert request.user_id == "u-1"
    assert request.provider == "gitlab"
    assert request.provider_repo_id == "42"
    assert request.branch == "release/2026.04"


# ---------------------------------------------------------------------------
# Error categories — single exception type
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_grpc_error_translates_to_fetch_error() -> None:
    """Any grpclib status (UNAVAILABLE / FAILED_PRECONDITION /
    INTERNAL) collapses into ``BranchProtectionFetchError`` so the
    upstream servicer catches one type."""
    stub = _StubStub(raises=GRPCError(Status.UNAVAILABLE, "forge service down"))

    with pytest.raises(BranchProtectionFetchError) as excinfo:
        await fetch_branch_protection(
            user_id="u-1", provider="github",
            provider_repo_id="acme/alpha", branch="main",
            forge_stub_factory=_factory(stub),
        )
    msg = str(excinfo.value).lower()
    assert "forge-service" in msg
    assert "unavailable" in msg


@pytest.mark.asyncio
async def test_failed_precondition_also_translates() -> None:
    """User-not-connected errors come back as FAILED_PRECONDITION from
    forge-service — same fold into BranchProtectionFetchError."""
    stub = _StubStub(
        raises=GRPCError(Status.FAILED_PRECONDITION, "user not connected"),
    )

    with pytest.raises(BranchProtectionFetchError) as excinfo:
        await fetch_branch_protection(
            user_id="u-1", provider="github",
            provider_repo_id="acme/alpha", branch="main",
            forge_stub_factory=_factory(stub),
        )
    assert "FAILED_PRECONDITION" in str(excinfo.value)
    assert "user not connected" in str(excinfo.value)


@pytest.mark.asyncio
async def test_generic_exception_translates_to_fetch_error() -> None:
    """RuntimeError on channel construction / asyncio internals folds
    into the same BranchProtectionFetchError shape."""
    stub = _StubStub(raises=RuntimeError("channel build failed"))

    with pytest.raises(BranchProtectionFetchError, match="channel build failed"):
        await fetch_branch_protection(
            user_id="u-1", provider="github",
            provider_repo_id="acme/alpha", branch="main",
            forge_stub_factory=_factory(stub),
        )


# ---------------------------------------------------------------------------
# Local validation — fail-fast (stub never called)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("missing_field",),
    [
        ("user_id",),
        ("provider",),
        ("provider_repo_id",),
        ("branch",),
    ],
)
async def test_empty_required_field_rejects_locally(
    missing_field: str,
) -> None:
    """Each required field gets an explicit local validation that
    must fire BEFORE the gRPC stub is contacted.  ``ValueError`` is
    distinct from ``BranchProtectionFetchError`` — caller bug vs
    upstream blip."""
    stub = _StubStub()
    base = {
        "user_id": "u-1",
        "provider": "github",
        "provider_repo_id": "acme/alpha",
        "branch": "main",
    }
    base[missing_field] = ""

    with pytest.raises(ValueError, match=missing_field):
        await fetch_branch_protection(
            user_id=base["user_id"],
            provider=base["provider"],
            provider_repo_id=base["provider_repo_id"],
            branch=base["branch"],
            forge_stub_factory=_factory(stub),
        )
    # Stub never invoked — fail-fast invariant.
    assert stub.captured.last_request is None
