"""Tests for ``RagServiceImpl.push_for_task`` (T8.3.4.b.2.b.2).

Mirror of ``test_servicer_commit_for_task.py``.  The handler is a thin
bridge between the ``PushForTaskRequest`` proto envelope and the
``push_for_task`` glue (T8.3.4.b.2.b.1).  Its only real responsibility
is **exception → gRPC status mapping**, with the policy-violation
branches serialising the offending reason codes into the error message
string in the wire format that T8.3.5 api-gateway parses to drive the
per-reason confirmation modal.

Status-mapping table (locked):

| Glue exception                       | gRPC status         | Wire message format             |
|---|---|---|
| ValueError                           | INVALID_ARGUMENT    | verbatim message                |
| BranchProtectionFetchError           | UNAVAILABLE         | verbatim message                |
| PolicyBlockedError(reasons)          | FAILED_PRECONDITION | "push blocked by policy: reasons=<codes>" |
| PolicyConfirmationsMissingError(...) | FAILED_PRECONDITION | "push requires confirmations: reasons=<codes>" |
| PushDispatchError                    | UNAVAILABLE         | verbatim message                |
| RuntimeError (catchall)              | INTERNAL            | verbatim message                |
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.rag.v1 import (
    PushForTaskRequest,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from rag_service.dispatch_push import (
    PushDispatchError,
    PushDispatchPermanentError,
    PushResult,
)
from rag_service.fetch_branch_protection import BranchProtectionFetchError
from rag_service.push_policy import (
    PolicyBlockedError,
    PolicyConfirmationsMissingError,
    PolicyReason,
)
from rag_service.servicer import RagServiceImpl

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_servicer(glue: Any) -> RagServiceImpl:
    """Build a RagServiceImpl with the push glue injected."""
    return RagServiceImpl(
        inner=MagicMock(),
        push_glue=glue,
    )


def _request(
    *,
    user_id: str = "u-1",
    project_id: str = "proj-1",
    task_id: str = "task-abc",
    vm_id: str = "vm-1",
    branch: str = "main",
    force_push: bool = False,
    confirmed_reasons: tuple[str, ...] = (),
    provider: str = "github",
    provider_repo_id: str = "acme/alpha",
    remote: str = "origin",
) -> PushForTaskRequest:
    return PushForTaskRequest(
        user_id=user_id,
        project_id=project_id,
        task_id=task_id,
        vm_id=vm_id,
        branch=branch,
        force_push=force_push,
        confirmed_reasons=list(confirmed_reasons),
        provider=provider,
        provider_repo_id=provider_repo_id,
        remote=remote,
    )


def _ok_push() -> PushResult:
    return PushResult(
        pushed_sha="0123456789abcdef0123456789abcdef01234567",
        remote_ref="refs/heads/main",
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_push_metadata_from_glue() -> None:
    glue = AsyncMock(return_value=_ok_push())
    servicer = _make_servicer(glue)

    out = await servicer.push_for_task(_request())

    assert out.pushed_sha == "0123456789abcdef0123456789abcdef01234567"
    assert out.remote_ref == "refs/heads/main"
    assert out.protection_unreadable_because == ""


@pytest.mark.asyncio
async def test_rules_the_forge_did_not_show_reach_the_response() -> None:
    blind = "Bitbucket did not show this connection the branch's restrictions"
    glue = AsyncMock(return_value=PushResult(
        pushed_sha="0123456789abcdef0123456789abcdef01234567", remote_ref="refs/heads/main",
        protection_unreadable_because=blind,
    ))

    out = await _make_servicer(glue).push_for_task(_request())

    assert out.protection_unreadable_because == blind


@pytest.mark.asyncio
async def test_all_request_fields_threaded_into_glue() -> None:
    captured: dict[str, Any] = {}

    async def _glue(**kwargs: Any) -> PushResult:
        captured.update(kwargs)
        return _ok_push()

    servicer = _make_servicer(_glue)
    await servicer.push_for_task(
        _request(
            user_id="u-x", project_id="proj-q", task_id="task-q", vm_id="vm-7",
            branch="feat-foo", force_push=True,
            confirmed_reasons=("protected_branch", "requires_approvals"),
            provider="gitlab", provider_repo_id="42", remote="upstream",
        ),
    )
    # ``confirmed_reasons`` becomes a tuple at the seam (proto repeated
    # → list → tuple) so the glue's set-difference logic works the same
    # way regardless of how the wire ships it.  ``project_id`` lands on
    # the audit row (T8.3.4.c.2) for project-scoped audit views.
    assert captured == {
        "user_id": "u-x",
        "project_id": "proj-q",
        "task_id": "task-q",
        "vm_id": "vm-7",
        "branch": "feat-foo",
        "force_push": True,
        "confirmed_reasons": ("protected_branch", "requires_approvals"),
        "provider": "gitlab",
        "provider_repo_id": "42",
        "remote": "upstream",
        "repo_name": "",
    }


@pytest.mark.asyncio
async def test_default_glue_used_when_none_supplied() -> None:
    """When no ``push_glue`` is injected, the servicer points at the
    real :func:`rag_service.push_for_task.push_for_task` function.
    Smoke-check via attribute identity — no need to actually invoke
    (the glue's own tests cover its behaviour)."""
    from rag_service import push_for_task as push_module

    servicer = RagServiceImpl(inner=MagicMock())
    assert servicer._push_glue is push_module.push_for_task  # noqa: SLF001


# ---------------------------------------------------------------------------
# Status mapping — policy violations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_policy_blocked_maps_to_failed_precondition_with_reason_codes() -> None:
    """``PolicyBlockedError`` → FAILED_PRECONDITION with the BLOCK
    reason codes serialised in the wire format api-gateway parses."""
    glue = AsyncMock(side_effect=PolicyBlockedError((
        PolicyReason.FORCE_PUSH_DISALLOWED,
        PolicyReason.FORCE_PUSH_USER_RESTRICTED,
    )))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.push_for_task(_request(force_push=True))

    assert excinfo.value.status == GRPCStatus.FAILED_PRECONDITION
    msg = str(excinfo.value.message)
    assert msg.startswith("push blocked by policy:")
    assert "reasons=force_push_disallowed,force_push_user_restricted" in msg


@pytest.mark.asyncio
async def test_policy_confirmations_missing_maps_to_failed_precondition() -> None:
    """``PolicyConfirmationsMissingError`` → FAILED_PRECONDITION with
    the **delta** reason codes (only the unticked ones).  Distinct
    gloss prefix from BLOCK so the UI can render different sections."""
    glue = AsyncMock(side_effect=PolicyConfirmationsMissingError((
        PolicyReason.REQUIRES_APPROVALS,
        PolicyReason.REQUIRED_STATUS_CHECKS,
    )))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.push_for_task(_request())

    assert excinfo.value.status == GRPCStatus.FAILED_PRECONDITION
    msg = str(excinfo.value.message)
    assert msg.startswith("push requires confirmations:")
    assert "reasons=requires_approvals,required_status_checks" in msg


@pytest.mark.asyncio
async def test_blocked_and_confirmations_have_distinct_gloss_prefixes() -> None:
    """The two policy-violation paths use different gloss prefixes so
    the api-gateway (T8.3.5) can pick which UI section to render
    without parsing the reason set."""
    blocked_glue = AsyncMock(side_effect=PolicyBlockedError(
        (PolicyReason.FORCE_PUSH_DISALLOWED,),
    ))
    missing_glue = AsyncMock(side_effect=PolicyConfirmationsMissingError(
        (PolicyReason.PROTECTED_BRANCH,),
    ))

    with pytest.raises(GRPCError) as blocked_exc:
        await _make_servicer(blocked_glue).push_for_task(_request())
    with pytest.raises(GRPCError) as missing_exc:
        await _make_servicer(missing_glue).push_for_task(_request())

    assert "blocked by policy" in str(blocked_exc.value.message)
    assert "blocked by policy" not in str(missing_exc.value.message)
    assert "requires confirmations" in str(missing_exc.value.message)
    assert "requires confirmations" not in str(blocked_exc.value.message)


# ---------------------------------------------------------------------------
# Status mapping — caller / upstream errors
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_value_error_maps_to_invalid_argument() -> None:
    """Glue's local validation surfaces caller bugs (empty vm_id /
    task_id / remote) as ValueError → INVALID_ARGUMENT 400."""
    glue = AsyncMock(side_effect=ValueError("vm_id is required"))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.push_for_task(_request(vm_id=""))

    assert excinfo.value.status == GRPCStatus.INVALID_ARGUMENT
    assert "vm_id" in str(excinfo.value.message)


@pytest.mark.asyncio
async def test_branch_protection_fetch_error_maps_to_unavailable() -> None:
    """Forge unreachable / 5xx → UNAVAILABLE 503.  Operator clicks
    retry once forge / transport stabilises."""
    glue = AsyncMock(side_effect=BranchProtectionFetchError("forge service down"))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.push_for_task(_request())

    assert excinfo.value.status == GRPCStatus.UNAVAILABLE
    assert "forge service down" in str(excinfo.value.message)


@pytest.mark.asyncio
async def test_push_dispatch_error_maps_to_unavailable() -> None:
    """Agent dispatch / git push subprocess failure → UNAVAILABLE.
    Push failures are transient (network blip, forge pre-receive,
    non-fast-forward) — operator clicks retry."""
    glue = AsyncMock(side_effect=PushDispatchError(
        "git push failed (exit 1): rejected (non-fast-forward)",
    ))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.push_for_task(_request())

    assert excinfo.value.status == GRPCStatus.UNAVAILABLE
    assert "git push failed" in str(excinfo.value.message)


@pytest.mark.asyncio
async def test_permanent_dispatch_error_maps_to_failed_precondition() -> None:
    """UNAVAILABLE/503 tells the operator "transient, press retry". On
    2026-08-21 they pressed it three times against an SSH host-key failure no
    retry could ever fix. FAILED_PRECONDITION → 409 says the opposite, and the
    message that travels with it names the machine and the command."""
    glue = AsyncMock(side_effect=PushDispatchPermanentError(
        "git push failed (exit 128) (non-retryable — SSH host-key/auth "
        "failure): Host key verification failed.",
    ))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.push_for_task(_request())

    assert excinfo.value.status == GRPCStatus.FAILED_PRECONDITION
    message = str(excinfo.value.message)
    # The gloss is the wire contract the api-gateway routes on; the agent's
    # sentence has to survive intact behind it.
    assert message.startswith("push blocked by remote transport: ")
    assert "Host key verification failed" in message


@pytest.mark.asyncio
async def test_transport_gloss_is_distinct_from_every_policy_gloss() -> None:
    """Four glosses now share one wire format. If the transport one ever
    collided with a policy prefix the api-gateway would render a confirmation
    modal for a broken machine."""
    glue = AsyncMock(side_effect=PushDispatchPermanentError("Host key verification failed."))
    with pytest.raises(GRPCError) as excinfo:
        await _make_servicer(glue).push_for_task(_request())
    message = str(excinfo.value.message)
    assert not message.startswith("push blocked by policy")
    assert not message.startswith("push requires confirmations")
    assert not message.startswith("push blocked by critical smells")


@pytest.mark.asyncio
async def test_runtime_error_maps_to_internal() -> None:
    """Any exception that isn't one of the modelled categories is a
    bug.  INTERNAL 500 + traceback in the rag-service log (via
    logger.exception) so the operator sees a generic error and ops
    sees the full stack."""
    glue = AsyncMock(side_effect=RuntimeError("unexpected boom"))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as excinfo:
        await servicer.push_for_task(_request())

    assert excinfo.value.status == GRPCStatus.INTERNAL
    assert "unexpected boom" in str(excinfo.value.message)
