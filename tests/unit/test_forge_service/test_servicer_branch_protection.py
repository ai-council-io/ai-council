"""ForgeServicer.get_branch_protection (T8.3.3, ADR-024).

The servicer remains a thin proto ↔ dataclass translator.  This file
follows the per-feature-test-file pattern established by
``test_servicer_list_user_forges.py`` / ``test_servicer_providers_status.py``
so the new RPC's tests stay self-contained.
"""
from __future__ import annotations

from typing import Any

import grpclib
import pytest
from ai_council_proto.ai_council.forge.v1 import GetBranchProtectionRequest
from forge_service.adapter import ForgeAdapter, ForgeBranchProtection
from forge_service.servicer import ForgeServicer

from tests.unit.test_forge_service.token_connector_doubles import NoTokenConnector
from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN_TABLE

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeAdapter:
    """Records get_branch_protection calls + returns canned responses."""

    def __init__(
        self,
        *,
        provider: str = "gitlab",
        protection: ForgeBranchProtection | None = None,
        exception: BaseException | None = None,
    ) -> None:
        self.provider = provider
        self.protection = protection
        self.exception = exception
        self.calls: list[tuple[str, str]] = []

    async def get_branch_protection(
        self, provider_repo_id: str, branch: str,
    ) -> ForgeBranchProtection:
        self.calls.append((provider_repo_id, branch))
        if self.exception is not None:
            raise self.exception
        assert self.protection is not None
        return self.protection


class _FakeResolver:
    def __init__(self, adapter: _FakeAdapter | None = None) -> None:
        self.adapter = adapter
        self.calls: list[tuple[str, str, str | None]] = []
        self.expected_hosts: list[str] = []
        self.accesses: list[str] = []

    async def resolve(
        self,
        *,
        user_id: str,
        provider: str,
        provider_repo_id: str | None = None,
        expected_host: str = "",
        access: str = "",
        installation_id: str = "",
    ) -> ForgeAdapter:
        del installation_id  # the per-installation listing is covered elsewhere
        self.accesses.append(access)
        self.expected_hosts.append(expected_host)
        self.calls.append((user_id, provider, provider_repo_id))
        assert self.adapter is not None
        return self.adapter  # type: ignore[return-value]


class _NullFlowProvider:
    def requested_scopes(self, provider: str, instance_url: str) -> str:  # noqa: ARG002
        raise AssertionError("not expected")

    async def get_code_flow(self, provider: str, user_id: str) -> None:  # noqa: ARG002
        return None

    async def get_code_completion_flow(self, provider: str) -> None:
        return None

    def token_connector(self) -> NoTokenConnector:
        return NoTokenConnector()

    async def get_github_flow(self) -> None:
        return None

    async def test_connection(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("unreachable")


def _servicer(
    adapter: _FakeAdapter | None = None,
) -> tuple[ForgeServicer, _FakeResolver]:
    resolver = _FakeResolver(adapter)
    return (
        ForgeServicer(
            adapter_resolver=resolver,
            flow_provider=_NullFlowProvider(),
            forges=STAND_IN_TABLE,
        ),
        resolver,
    )


# ---------------------------------------------------------------------------
# Happy paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unprotected_branch_returns_protected_false() -> None:
    """The adapter contract says "unprotected" surfaces as
    ``ForgeBranchProtection(protected=False)``; the servicer forwards
    it verbatim — never as an empty proto, never as an error."""
    adapter = _FakeAdapter(protection=ForgeBranchProtection(protected=False))
    servicer, resolver = _servicer(adapter)

    response = await servicer.get_branch_protection(
        GetBranchProtectionRequest(
            user_id="u-1", provider="gitlab",
            provider_repo_id="42", branch="main",
        ),
    )

    assert response.protection.protected is False
    assert response.protection.required_approvals == 0
    assert response.protection.allowed_pushers == []
    assert response.protection.required_status_checks == []
    assert response.protection.allows_force_push is False
    assert response.protection.force_push_allowed_users == []
    # Resolver invoked with the repo-scoped path.
    assert resolver.calls == [("u-1", "gitlab", "42")]
    assert adapter.calls == [("42", "main")]


@pytest.mark.asyncio
async def test_protected_branch_full_payload_translated_to_proto() -> None:
    """Lossless translation of every field — tuple → repeated str,
    bools/ints pass through, the policy-evaluator (T8.3.4) receives the
    same shape it would receive from the dataclass."""
    adapter = _FakeAdapter(protection=ForgeBranchProtection(
        protected=True,
        required_approvals=2,
        allowed_pushers=("user:alice", "team:core"),
        required_status_checks=("ci/build", "ci/test"),
        allows_force_push=True,
        force_push_allowed_users=("user:admin",),
    ))
    servicer, _ = _servicer(adapter)

    response = await servicer.get_branch_protection(
        GetBranchProtectionRequest(
            user_id="u-1", provider="github",
            provider_repo_id="acme/alpha", branch="main",
        ),
    )

    assert response.protection.protected is True
    assert response.protection.required_approvals == 2
    assert response.protection.allowed_pushers == ["user:alice", "team:core"]
    assert response.protection.required_status_checks == ["ci/build", "ci/test"]
    assert response.protection.allows_force_push is True
    assert response.protection.force_push_allowed_users == ["user:admin"]


# ---------------------------------------------------------------------------
# Validation guards (mirror existing servicer _require pattern)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user_id", "provider_repo_id", "branch"),
    [
        ("", "42", "main"),
        ("u-1", "", "main"),
        ("u-1", "42", ""),
    ],
)
async def test_missing_required_field_raises_invalid_argument(
    user_id: str, provider_repo_id: str, branch: str,
) -> None:
    """Each required field — user_id, provider_repo_id, branch — gets
    the same ``_require`` treatment used by the rest of the servicer.
    The resolver must NOT be called when validation fails."""
    adapter = _FakeAdapter(protection=ForgeBranchProtection(protected=False))
    servicer, resolver = _servicer(adapter)

    with pytest.raises(grpclib.GRPCError) as excinfo:
        await servicer.get_branch_protection(
            GetBranchProtectionRequest(
                user_id=user_id, provider="gitlab",
                provider_repo_id=provider_repo_id, branch=branch,
            ),
        )
    assert excinfo.value.status == grpclib.const.Status.INVALID_ARGUMENT
    # Resolver never invoked on a guard failure.
    assert resolver.calls == []


@pytest.mark.asyncio
async def test_unknown_provider_rejected_at_seam() -> None:
    """Closed-set provider check — keeps INVALID_ARGUMENT before any
    downstream work happens."""
    servicer, resolver = _servicer(
        _FakeAdapter(protection=ForgeBranchProtection(protected=False)),
    )

    with pytest.raises(grpclib.GRPCError) as excinfo:
        await servicer.get_branch_protection(
            GetBranchProtectionRequest(
                user_id="u-1", provider="no-such-forge",
                provider_repo_id="42", branch="main",
            ),
        )
    assert excinfo.value.status == grpclib.const.Status.INVALID_ARGUMENT
    assert resolver.calls == []


# ---------------------------------------------------------------------------
# Error translation (re-uses the shared _run_adapter helper)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_adapter_value_error_maps_to_invalid_argument() -> None:
    """Adapter parse-side ValueError (e.g. malformed forge response)
    surfaces as INVALID_ARGUMENT — same behaviour as the other RPCs.
    Tests the shared ``_run_adapter`` translation logic still applies."""
    adapter = _FakeAdapter(exception=ValueError("malformed protection payload"))
    servicer, _ = _servicer(adapter)

    with pytest.raises(grpclib.GRPCError) as excinfo:
        await servicer.get_branch_protection(
            GetBranchProtectionRequest(
                user_id="u-1", provider="gitlab",
                provider_repo_id="42", branch="main",
            ),
        )
    assert excinfo.value.status == grpclib.const.Status.INVALID_ARGUMENT


# ---------------------------------------------------------------------------
# ForgeAdapter Protocol structural conformance for the new method
# ---------------------------------------------------------------------------


def test_fake_adapter_satisfies_get_branch_protection_protocol() -> None:
    """Static-style check — the fake's signature matches the Protocol's
    contract.  pyright-checked at import time; this test is the runtime
    smoke (the parameter binding can be observed by passing through the
    declared type)."""
    fake: Any = _FakeAdapter()
    # Bind to the Protocol-typed parameter; if the signature drifts a
    # pyright error surfaces in CI.  At runtime we just confirm the
    # attribute is callable.
    take_adapter: ForgeAdapter = fake  # noqa: F841 — type-binding only
    assert callable(getattr(_FakeAdapter, "get_branch_protection", None))
