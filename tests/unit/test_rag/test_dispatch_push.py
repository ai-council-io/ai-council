"""Tests for the rag-service Push dispatch helper (T8.3.4.b.1).

Mirror of ``test_dispatch_commit.py`` for the agent's ``Push`` op
(T8.3.2). The helper builds the typed DispatchToAgent envelope,
returns a small ``PushResult`` dataclass on success, and folds both
agent-side ``RpcResponse.error`` (canonical phrases from
``council_agent.handlers.push``) and transport exceptions into a
single ``PushDispatchError`` so the upstream rag-service ``PushForTask``
servicer (T8.3.4.b.2) has one thing to catch.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    PushResponse,
    RpcResponse,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_shared.agent_budgets import PUSH_BUDGET_SECONDS
from ai_council_shared.grpc_client import deadline_for_budget
from grpclib import GRPCError, Status
from rag_service.dispatch_push import (
    AgentStubFactory,
    PushDispatchError,
    PushDispatchPermanentError,
    PushResult,
    dispatch_push,
)


@dataclass
class _Captured:
    last_request: DispatchToAgentRequest | None = None
    last_timeout: float | None = None


class _StubStub:
    """Minimal stand-in for ``AgentGatewayServiceStub.dispatch_to_agent``."""

    def __init__(
        self,
        *,
        pushed_sha: str = "0123456789abcdef0123456789abcdef01234567",
        remote_ref: str = "refs/heads/main",
        agent_error: str = "",
        raises: BaseException | None = None,
    ) -> None:
        self._pushed_sha = pushed_sha
        self._remote_ref = remote_ref
        self._agent_error = agent_error
        self._raises = raises
        self.captured = _Captured()

    async def dispatch_to_agent(
        self,
        request: DispatchToAgentRequest,
        *,
        timeout: float | None = None,
    ) -> DispatchToAgentResponse:
        self.captured.last_request = request
        self.captured.last_timeout = timeout
        if self._raises is not None:
            raise self._raises
        return DispatchToAgentResponse(
            rpc_response=RpcResponse(
                request_id=request.rpc_request.request_id,
                error=self._agent_error,
                push=PushResponse(
                    pushed_sha=self._pushed_sha if not self._agent_error else "",
                    remote_ref=self._remote_ref if not self._agent_error else "",
                ),
            ),
        )


def _factory(stub: _StubStub) -> AgentStubFactory:
    """Wrap a stub in a factory matching the helper's Protocol seam."""
    return cast(AgentStubFactory, lambda: stub)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_push_result_with_sha_and_ref() -> None:
    stub = _StubStub(
        pushed_sha="a" * 40, remote_ref="refs/heads/feat-foo",
    )
    result = await dispatch_push(
        vm_id="vm-1", task_id="abc",
        remote="origin", branch="feat-foo",
        provider="github", provider_repo_id="acme/alpha",
        agent_stub_factory=_factory(stub),
    )

    assert isinstance(result, PushResult)
    assert result.pushed_sha == "a" * 40
    assert result.remote_ref == "refs/heads/feat-foo"


@pytest.mark.asyncio
async def test_envelope_threads_all_payload_fields() -> None:
    stub = _StubStub()
    await dispatch_push(
        vm_id="vm-1", task_id="abc",
        remote="origin", branch="feat-foo",
        provider="gitlab", provider_repo_id="42",
        agent_stub_factory=_factory(stub),
    )

    request = stub.captured.last_request
    assert request is not None
    assert request.vm_id == "vm-1"
    rpc = request.rpc_request
    assert len(rpc.request_id) >= 32  # uuid4().hex
    push = rpc.push
    assert push is not None
    assert push.task_id == "abc"
    assert push.remote == "origin"
    assert push.branch == "feat-foo"
    assert push.provider == "gitlab"
    assert push.provider_repo_id == "42"


@pytest.mark.asyncio
async def test_consecutive_calls_use_distinct_request_ids() -> None:
    """The agent-gateway InFlightRegistry rejects ALREADY_EXISTS for
    duplicate request_ids — each helper call MUST mint a fresh uuid4.
    """
    stub_a = _StubStub()
    stub_b = _StubStub()

    await dispatch_push(
        vm_id="vm-1", task_id="abc",
        remote="origin", branch="main",
        provider="github", provider_repo_id="x/y",
        agent_stub_factory=_factory(stub_a),
    )
    await dispatch_push(
        vm_id="vm-1", task_id="abc",
        remote="origin", branch="main",
        provider="github", provider_repo_id="x/y",
        agent_stub_factory=_factory(stub_b),
    )

    assert stub_a.captured.last_request is not None
    assert stub_b.captured.last_request is not None
    assert (
        stub_a.captured.last_request.rpc_request.request_id
        != stub_b.captured.last_request.rpc_request.request_id
    )


# ---------------------------------------------------------------------------
# Timeout forwarding
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_explicit_budget_threads_into_both_layers() -> None:
    """Budget rides the request; the transport deadline is DERIVED."""
    stub = _StubStub()
    await dispatch_push(
        vm_id="vm-1", task_id="abc",
        remote="origin", branch="main",
        provider="github", provider_repo_id="x/y",
        timeout_seconds=42.0,
        agent_stub_factory=_factory(stub),
    )
    assert stub.captured.last_timeout == deadline_for_budget(42.0)
    # Budget serialised onto the proto for the agent-gateway's own
    # wait_for.
    request = stub.captured.last_request
    assert request is not None
    assert request.timeout_seconds == 42


@pytest.mark.asyncio
async def test_default_budget_and_derived_transport() -> None:
    """Push includes the agent-initiated RequestPushCredential
    round-trip (T8.3.0/T8.3.1) — the shared budget covers it and the
    transport gets budget + margin."""
    stub = _StubStub()
    await dispatch_push(
        vm_id="vm-1", task_id="abc",
        remote="origin", branch="main",
        provider="github", provider_repo_id="x/y",
        agent_stub_factory=_factory(stub),
    )
    request = stub.captured.last_request
    assert request is not None
    assert request.timeout_seconds == PUSH_BUDGET_SECONDS
    assert stub.captured.last_timeout == deadline_for_budget(
        PUSH_BUDGET_SECONDS,
    )


# ---------------------------------------------------------------------------
# Error categories — agent error / transport error / generic exception
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_error_propagates_verbatim_into_dispatch_error() -> None:
    """Canonical phrase ``git push failed (exit N): …`` from the agent
    handler must reach the helper's exception unchanged so any
    upstream log / audit row preserves it."""
    stub = _StubStub(agent_error="git push failed (exit 1): rejected (non-fast-forward)")

    with pytest.raises(PushDispatchError, match="git push failed"):
        await dispatch_push(
            vm_id="vm-1", task_id="abc",
            remote="origin", branch="main",
            provider="github", provider_repo_id="x/y",
            agent_stub_factory=_factory(stub),
        )


@pytest.mark.asyncio
async def test_ssh_host_key_error_raises_the_permanent_subclass() -> None:
    """The 2026-08-21 error, verbatim from the audit_log row.

    It must NOT ride the same exception that means "transient, press retry":
    an SSH host-key failure under systemd has no TTY to accept a key and fails
    identically forever. The subclass is what lets the servicer answer 409.
    """
    stub = _StubStub(agent_error=(
        "git push failed (exit 128): Host key verification failed.\r\n"
        "fatal: Could not read from remote repository."
    ))

    with pytest.raises(PushDispatchPermanentError, match="Host key verification"):
        await dispatch_push(
            vm_id="vm-1", task_id="abc",
            remote="origin", branch="main",
            provider="gitlab", provider_repo_id="200",
            agent_stub_factory=_factory(stub),
        )


@pytest.mark.asyncio
async def test_permanent_is_classified_from_the_message_not_a_flag() -> None:
    """Classified on the agent's TEXT on purpose: the VM that hits this error
    is, by definition, one whose toolkit has not been updated — it still sends
    the old unadorned string."""
    stub = _StubStub(agent_error="git push failed (exit 128): Permission denied (publickey).")

    with pytest.raises(PushDispatchPermanentError):
        await dispatch_push(
            vm_id="vm-1", task_id="abc",
            remote="origin", branch="main",
            provider="gitlab", provider_repo_id="200",
            agent_stub_factory=_factory(stub),
        )


@pytest.mark.asyncio
async def test_non_fast_forward_stays_the_retryable_error() -> None:
    """Sibling assertion: the permanent branch must not swallow the ordinary
    rejection a rebase really does fix."""
    stub = _StubStub(agent_error="git push failed (exit 1): rejected (non-fast-forward)")

    with pytest.raises(PushDispatchError) as excinfo:
        await dispatch_push(
            vm_id="vm-1", task_id="abc",
            remote="origin", branch="main",
            provider="github", provider_repo_id="x/y",
            agent_stub_factory=_factory(stub),
        )
    assert not isinstance(excinfo.value, PushDispatchPermanentError)


@pytest.mark.asyncio
async def test_credential_mint_error_propagates() -> None:
    """``credential mint failed: …`` is another canonical agent-side
    phrase — also must propagate verbatim."""
    stub = _StubStub(
        agent_error="credential mint failed: user not connected to forge",
    )

    with pytest.raises(PushDispatchError, match="credential mint failed"):
        await dispatch_push(
            vm_id="vm-1", task_id="abc",
            remote="origin", branch="main",
            provider="github", provider_repo_id="x/y",
            agent_stub_factory=_factory(stub),
        )


@pytest.mark.asyncio
async def test_grpc_unavailable_translates_to_dispatch_error() -> None:
    stub = _StubStub(raises=GRPCError(Status.UNAVAILABLE, "service down"))

    with pytest.raises(PushDispatchError) as excinfo:
        await dispatch_push(
            vm_id="vm-1", task_id="abc",
            remote="origin", branch="main",
            provider="github", provider_repo_id="x/y",
            agent_stub_factory=_factory(stub),
        )
    assert "agent-gateway" in str(excinfo.value).lower()
    assert "unavailable" in str(excinfo.value).lower()


@pytest.mark.asyncio
async def test_generic_exception_translates_to_dispatch_error() -> None:
    """Any other Exception (RuntimeError on channel construction,
    asyncio.CancelledError… well, except CancelledError; that's a
    BaseException intentionally not caught here) maps into a single
    PushDispatchError so the upstream servicer has one thing to
    catch."""
    stub = _StubStub(raises=RuntimeError("channel build failed"))

    with pytest.raises(PushDispatchError, match="channel build failed"):
        await dispatch_push(
            vm_id="vm-1", task_id="abc",
            remote="origin", branch="main",
            provider="github", provider_repo_id="x/y",
            agent_stub_factory=_factory(stub),
        )


# ---------------------------------------------------------------------------
# Local validation — fail-fast (stub never called)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "missing_field"),
    [
        ({"vm_id": ""}, "vm_id"),
        ({"task_id": ""}, "task_id"),
        ({"remote": ""}, "remote"),
        ({"branch": ""}, "branch"),
        ({"provider": ""}, "provider"),
        ({"provider_repo_id": ""}, "provider_repo_id"),
    ],
)
async def test_empty_required_field_rejects_locally(
    kwargs: dict[str, str], missing_field: str,
) -> None:
    """Each required field gets an explicit local validation that
    must fire BEFORE the gRPC stub is contacted — saves the
    round-trip and gives a precise error to the upstream caller."""
    stub = _StubStub()
    base: dict[str, str] = {
        "vm_id": "vm-1", "task_id": "abc",
        "remote": "origin", "branch": "main",
        "provider": "github", "provider_repo_id": "x/y",
    }
    base.update(kwargs)

    with pytest.raises(PushDispatchError, match=missing_field):
        await dispatch_push(
            vm_id=base["vm_id"],
            task_id=base["task_id"],
            remote=base["remote"],
            branch=base["branch"],
            provider=base["provider"],
            provider_repo_id=base["provider_repo_id"],
            agent_stub_factory=_factory(stub),
        )
    # Stub never invoked — fail-fast invariant.
    assert stub.captured.last_request is None
