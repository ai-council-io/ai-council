"""Tests for ``push_for_task`` glue (T8.3.4.b.2.b.1, ADR-024 §4).

Sequential orchestration: smell-delta gate → fetch protection → resolve
forge_login → evaluate → dispatch.  Tests pin:

* the call ordering (fetch → resolve → evaluate → dispatch);
* the fail-fast invariant (each step's failure short-circuits the
  rest — dispatch in particular MUST NOT run when the policy gate
  raises);
* policy violations surface as the typed ``PolicyBlockedError`` /
  ``PolicyConfirmationsMissingError`` exceptions carrying the offending
  reasons (so the servicer can render them as gRPC details).
* every BLOCK reason reaches PolicyBlockedError.reasons verbatim.
* every confirmation tick is matched by stable string code (NOT
  PolicyReason enum identity) so the api-gateway round-trip works.
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.forge.v1 import ForgeBranchProtection
from rag_service.dispatch_push import PushResult
from rag_service.push_for_task import push_for_task
from rag_service.push_policy import (
    PolicyBlockedError,
    PolicyConfirmationsMissingError,
    PolicyDecision,
    PolicyReason,
    PushActor,
    PushIntent,
    PushPolicyEvaluator,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ok_push() -> PushResult:
    return PushResult(
        pushed_sha="0123456789abcdef0123456789abcdef01234567",
        remote_ref="refs/heads/main",
    )


class _RecordingEvaluator:
    """PushPolicyEvaluator double that records the evaluate(...) call."""

    def __init__(self, decision: PolicyDecision) -> None:
        self.decision = decision
        self.calls: list[tuple[ForgeBranchProtection, PushIntent, PushActor]] = []

    def evaluate(
        self,
        protection: ForgeBranchProtection,
        intent: PushIntent,
        actor: PushActor,
    ) -> PolicyDecision:
        self.calls.append((protection, intent, actor))
        return self.decision


# ---------------------------------------------------------------------------
# Happy paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_call_order_fetch_resolve_evaluate_dispatch() -> None:
    """Each step must run after the previous one returns.  Critical
    for fail-fast — if fetch raises, resolve / evaluate / dispatch
    never run."""
    call_order: list[str] = []

    async def fake_fetch(**_: object) -> ForgeBranchProtection:
        call_order.append("fetch")
        return ForgeBranchProtection(protected=False)

    async def fake_resolve(_user_id: str) -> str:
        call_order.append("resolve")
        return ""

    evaluator = _RecordingEvaluator(PolicyDecision(allowed=True))

    async def fake_dispatch(**_: object) -> PushResult:
        call_order.append("dispatch")
        return _ok_push()

    await push_for_task(
        user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
        branch="main", force_push=False, confirmed_reasons=(),
        provider="github", provider_repo_id="acme/alpha", remote="origin",
        fetch_protection=fake_fetch,
        resolve_forge_login=fake_resolve,
        evaluator=evaluator,  # type: ignore[arg-type]
        dispatch=fake_dispatch,
    )

    assert call_order == ["fetch", "resolve", "dispatch"]
    # Evaluate landed between resolve and dispatch.
    assert len(evaluator.calls) == 1


@pytest.mark.asyncio
async def test_unprotected_branch_dispatches_with_no_confirmations() -> None:
    """Unprotected branch → ``PolicyDecision(allowed=True, ...=())`` →
    dispatch runs with empty confirmed_reasons (operator didn't need
    to tick anything)."""
    fake_fetch = AsyncMock(return_value=ForgeBranchProtection(protected=False))
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(allowed=True))
    fake_dispatch = AsyncMock(return_value=_ok_push())

    result = await push_for_task(
        user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
        branch="main", force_push=False, confirmed_reasons=(),
        provider="github", provider_repo_id="acme/alpha", remote="origin",
        fetch_protection=fake_fetch,
        resolve_forge_login=fake_resolve,
        evaluator=evaluator,  # type: ignore[arg-type]
        dispatch=fake_dispatch,
    )

    assert isinstance(result, PushResult)
    fake_dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_dispatch_kwargs_threaded_correctly() -> None:
    """Every value the operator supplies must reach the agent
    dispatcher unchanged: vm_id, task_id, remote, branch, provider,
    provider_repo_id."""
    fake_fetch = AsyncMock(return_value=ForgeBranchProtection(protected=False))
    fake_resolve = AsyncMock(return_value="")
    evaluator = _RecordingEvaluator(PolicyDecision(allowed=True))
    fake_dispatch = AsyncMock(return_value=_ok_push())

    await push_for_task(
        user_id="u-1", project_id="proj-1", task_id="task-abc", vm_id="vm-99",
        branch="feat-foo", force_push=True, confirmed_reasons=(),
        provider="gitlab", provider_repo_id="42", remote="origin",
        fetch_protection=fake_fetch,
        resolve_forge_login=fake_resolve,
        evaluator=evaluator,  # type: ignore[arg-type]
        dispatch=fake_dispatch,
    )

    fake_dispatch.assert_awaited_once_with(
        vm_id="vm-99", task_id="task-abc", remote="origin",
        branch="feat-foo", provider="gitlab", provider_repo_id="42",
        repo_name="",
    )


@pytest.mark.asyncio
async def test_evaluator_receives_intent_and_actor_from_user_inputs() -> None:
    """The intent's ``branch`` + ``force_push`` and the actor's
    ``user_id`` + ``forge_login`` come straight from the call args /
    resolver output respectively."""
    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=True),
    )
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(
        allowed=True,
        requires_confirmation=(PolicyReason.PROTECTED_BRANCH,),
    ))
    fake_dispatch = AsyncMock(return_value=_ok_push())

    await push_for_task(
        user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
        branch="main", force_push=True,
        confirmed_reasons=("protected_branch",),
        provider="github", provider_repo_id="acme/alpha", remote="origin",
        fetch_protection=fake_fetch,
        resolve_forge_login=fake_resolve,
        evaluator=evaluator,  # type: ignore[arg-type]
        dispatch=fake_dispatch,
    )

    assert len(evaluator.calls) == 1
    protection, intent, actor = evaluator.calls[0]
    assert protection.protected is True
    assert intent.branch == "main"
    assert intent.force_push is True
    assert actor.user_id == "u-1"
    assert actor.forge_login == "alice"


@pytest.mark.asyncio
async def test_default_resolve_forge_login_returns_empty() -> None:
    """When no resolver is injected, the default returns ``""`` per
    T8.3.4.a's conservative-on-uncertainty contract."""
    captured_logins: list[str] = []

    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=False),
    )

    class _CaptureEvaluator:
        def evaluate(
            self, _p: ForgeBranchProtection, _i: PushIntent, actor: PushActor,
        ) -> PolicyDecision:
            captured_logins.append(actor.forge_login)
            return PolicyDecision(allowed=True)

    fake_dispatch = AsyncMock(return_value=_ok_push())

    await push_for_task(
        user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
        branch="main", force_push=False, confirmed_reasons=(),
        provider="github", provider_repo_id="acme/alpha", remote="origin",
        fetch_protection=fake_fetch,
        # NO resolve_forge_login passed → default fires.
        evaluator=_CaptureEvaluator(),  # type: ignore[arg-type]
        dispatch=fake_dispatch,
    )

    assert captured_logins == [""]


# ---------------------------------------------------------------------------
# Policy violation paths — typed exceptions, dispatch never runs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_blocks_non_empty_raises_policy_blocked_dispatch_skipped() -> None:
    """``decision.blocks`` non-empty → ``PolicyBlockedError`` carrying the
    full block tuple.  ``dispatch`` MUST NOT be awaited."""
    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=True, allows_force_push=False),
    )
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(
        allowed=False,
        requires_confirmation=(PolicyReason.PROTECTED_BRANCH,),
        blocks=(PolicyReason.FORCE_PUSH_DISALLOWED,),
    ))
    fake_dispatch = AsyncMock(return_value=_ok_push())

    with pytest.raises(PolicyBlockedError) as excinfo:
        await push_for_task(
            user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
            branch="main", force_push=True, confirmed_reasons=(),
            provider="github", provider_repo_id="acme/alpha",
            remote="origin",
            fetch_protection=fake_fetch,
            resolve_forge_login=fake_resolve,
            evaluator=evaluator,  # type: ignore[arg-type]
            dispatch=fake_dispatch,
        )

    assert excinfo.value.reasons == (PolicyReason.FORCE_PUSH_DISALLOWED,)
    fake_dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_blocks_take_priority_over_missing_confirmations() -> None:
    """A decision with both blocks AND missing confirmations →
    ``PolicyBlockedError`` (the harder gate) — dispatch never runs.
    Operator's UI sees the BLOCK section first per the documented
    reading order."""
    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=True),
    )
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(
        allowed=False,
        requires_confirmation=(PolicyReason.PROTECTED_BRANCH,),
        blocks=(PolicyReason.FORCE_PUSH_DISALLOWED,),
    ))
    fake_dispatch = AsyncMock(return_value=_ok_push())

    with pytest.raises(PolicyBlockedError):
        await push_for_task(
            user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
            branch="main", force_push=True,
            # Even with confirmations supplied, BLOCK still wins.
            confirmed_reasons=("protected_branch",),
            provider="github", provider_repo_id="acme/alpha",
            remote="origin",
            fetch_protection=fake_fetch,
            resolve_forge_login=fake_resolve,
            evaluator=evaluator,  # type: ignore[arg-type]
            dispatch=fake_dispatch,
        )

    fake_dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_confirmations_raises_with_delta_only() -> None:
    """Operator ticked some but not all required reasons → the
    exception's ``reasons`` is the **delta** (missing ones), not the
    full requires_confirmation list."""
    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=True),
    )
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(
        allowed=True,
        requires_confirmation=(
            PolicyReason.PROTECTED_BRANCH,
            PolicyReason.REQUIRES_APPROVALS,
            PolicyReason.REQUIRED_STATUS_CHECKS,
        ),
    ))
    fake_dispatch = AsyncMock(return_value=_ok_push())

    with pytest.raises(PolicyConfirmationsMissingError) as excinfo:
        await push_for_task(
            user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
            branch="main", force_push=False,
            confirmed_reasons=("protected_branch",),
            provider="github", provider_repo_id="acme/alpha",
            remote="origin",
            fetch_protection=fake_fetch,
            resolve_forge_login=fake_resolve,
            evaluator=evaluator,  # type: ignore[arg-type]
            dispatch=fake_dispatch,
        )

    # Delta — only the unticked ones, in evaluator order.
    assert excinfo.value.reasons == (
        PolicyReason.REQUIRES_APPROVALS,
        PolicyReason.REQUIRED_STATUS_CHECKS,
    )
    fake_dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_all_confirmations_supplied_dispatches() -> None:
    """All required reasons ticked → no missing-confirmations error
    → dispatch runs."""
    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=True),
    )
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(
        allowed=True,
        requires_confirmation=(
            PolicyReason.PROTECTED_BRANCH,
            PolicyReason.REQUIRES_APPROVALS,
        ),
    ))
    fake_dispatch = AsyncMock(return_value=_ok_push())

    result = await push_for_task(
        user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
        branch="main", force_push=False,
        confirmed_reasons=("protected_branch", "requires_approvals"),
        provider="github", provider_repo_id="acme/alpha", remote="origin",
        fetch_protection=fake_fetch,
        resolve_forge_login=fake_resolve,
        evaluator=evaluator,  # type: ignore[arg-type]
        dispatch=fake_dispatch,
    )

    assert isinstance(result, PushResult)
    fake_dispatch.assert_awaited_once()


# ---------------------------------------------------------------------------
# Failure pass-through
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_error_propagates_resolve_evaluate_dispatch_skipped() -> None:
    """``BranchProtectionFetchError`` from step 1 short-circuits — none
    of resolve / evaluate / dispatch run."""
    from rag_service.fetch_branch_protection import BranchProtectionFetchError

    fake_fetch = AsyncMock(side_effect=BranchProtectionFetchError("forge down"))
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(allowed=True))
    fake_dispatch = AsyncMock(return_value=_ok_push())

    with pytest.raises(BranchProtectionFetchError, match="forge down"):
        await push_for_task(
            user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
            branch="main", force_push=False, confirmed_reasons=(),
            provider="github", provider_repo_id="acme/alpha",
            remote="origin",
            fetch_protection=fake_fetch,
            resolve_forge_login=fake_resolve,
            evaluator=evaluator,  # type: ignore[arg-type]
            dispatch=fake_dispatch,
        )

    fake_resolve.assert_not_awaited()
    fake_dispatch.assert_not_awaited()
    assert evaluator.calls == []


@pytest.mark.asyncio
async def test_dispatch_error_propagates_verbatim() -> None:
    """``PushDispatchError`` from step 4 propagates unchanged — the
    upstream servicer is the one that maps it to UNAVAILABLE."""
    from rag_service.dispatch_push import PushDispatchError

    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=False),
    )
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(allowed=True))
    fake_dispatch = AsyncMock(
        side_effect=PushDispatchError("git push failed (exit 1): rejected"),
    )

    with pytest.raises(PushDispatchError, match="git push failed"):
        await push_for_task(
            user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
            branch="main", force_push=False, confirmed_reasons=(),
            provider="github", provider_repo_id="acme/alpha",
            remote="origin",
            fetch_protection=fake_fetch,
            resolve_forge_login=fake_resolve,
            evaluator=evaluator,  # type: ignore[arg-type]
            dispatch=fake_dispatch,
        )


# ---------------------------------------------------------------------------
# Local validation — fail-fast (fetch never called)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("missing_field",),
    [("vm_id",), ("task_id",), ("remote",)],
)
async def test_empty_caller_field_rejects_locally(missing_field: str) -> None:
    """vm_id / task_id / remote — fields the fetch helper doesn't see —
    must validate locally so we don't waste a forge round-trip on
    obvious caller bugs."""
    fake_fetch = AsyncMock()
    base = {
        "user_id": "u-1", "task_id": "t-1", "vm_id": "vm-1",
        "remote": "origin",
    }
    base[missing_field] = ""

    with pytest.raises(ValueError, match=missing_field):
        await push_for_task(
            user_id=base["user_id"],
            project_id="proj-1",
            task_id=base["task_id"],
            vm_id=base["vm_id"],
            branch="main", force_push=False, confirmed_reasons=(),
            provider="github", provider_repo_id="acme/alpha",
            remote=base["remote"],
            fetch_protection=fake_fetch,
        )

    fake_fetch.assert_not_awaited()


# ---------------------------------------------------------------------------
# PushPolicyEvaluator default
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_default_evaluator_used_when_none_supplied() -> None:
    """When no evaluator is injected the glue constructs a plain
    :class:`PushPolicyEvaluator` (no role-bypass map).  Smoke-check via
    a protected branch with no other restrictions → 1 reason, all
    confirmed → dispatch runs."""
    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=True),
    )
    fake_resolve = AsyncMock(return_value="alice")
    fake_dispatch = AsyncMock(return_value=_ok_push())

    result = await push_for_task(
        user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
        branch="main", force_push=False,
        confirmed_reasons=("protected_branch",),
        provider="github", provider_repo_id="acme/alpha", remote="origin",
        fetch_protection=fake_fetch,
        resolve_forge_login=fake_resolve,
        # NO evaluator → real PushPolicyEvaluator() fires.
        dispatch=fake_dispatch,
    )

    assert isinstance(result, PushResult)
    fake_dispatch.assert_awaited_once()


# ---------------------------------------------------------------------------
# Audit firing — T8.3.4.c.2 wiring
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_fires_on_success_path_with_pushed_action() -> None:
    """Allow path → ``record_audit(action='pushed', payload_extra=
    {pushed_sha, remote_ref})``.  The row exists by the time the
    operator sees the success response."""
    fake_fetch = AsyncMock(return_value=ForgeBranchProtection(protected=False))
    fake_resolve = AsyncMock(return_value="")
    evaluator = _RecordingEvaluator(PolicyDecision(allowed=True))
    fake_dispatch = AsyncMock(return_value=_ok_push())
    fake_audit = AsyncMock(return_value=None)

    await push_for_task(
        user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
        branch="main", force_push=False, confirmed_reasons=(),
        provider="github", provider_repo_id="acme/alpha", remote="origin",
        fetch_protection=fake_fetch,
        resolve_forge_login=fake_resolve,
        evaluator=evaluator,  # type: ignore[arg-type]
        dispatch=fake_dispatch,
        record_audit=fake_audit,
    )

    fake_audit.assert_awaited_once()
    assert fake_audit.await_args is not None
    kwargs = fake_audit.await_args.kwargs
    assert kwargs["action"] == "pushed"
    assert kwargs["user_id"] == "u-1"
    assert kwargs["project_id"] == "proj-1"
    assert kwargs["task_id"] == "t-1"
    assert kwargs["branch"] == "main"
    assert kwargs["force_push"] is False
    assert kwargs["payload_extra"] == {
        "pushed_sha": "0123456789abcdef0123456789abcdef01234567",
        "remote_ref": "refs/heads/main",
        "protection_unreadable_because": "",
    }


@pytest.mark.asyncio
async def test_audit_fires_on_policy_blocked_with_reasons_payload() -> None:
    """BLOCK path → ``record_audit(action='policy_blocked',
    payload_extra={blocks, requires_confirmation, confirmed_reasons})``
    BEFORE :class:`PolicyBlockedError` is re-raised."""
    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=True, allows_force_push=False),
    )
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(
        allowed=False,
        requires_confirmation=(PolicyReason.PROTECTED_BRANCH,),
        blocks=(PolicyReason.FORCE_PUSH_DISALLOWED,),
    ))
    fake_dispatch = AsyncMock(return_value=_ok_push())
    fake_audit = AsyncMock(return_value=None)

    with pytest.raises(PolicyBlockedError):
        await push_for_task(
            user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
            branch="main", force_push=True, confirmed_reasons=(),
            provider="github", provider_repo_id="acme/alpha", remote="origin",
            fetch_protection=fake_fetch,
            resolve_forge_login=fake_resolve,
            evaluator=evaluator,  # type: ignore[arg-type]
            dispatch=fake_dispatch,
            record_audit=fake_audit,
        )

    fake_audit.assert_awaited_once()
    assert fake_audit.await_args is not None
    kwargs = fake_audit.await_args.kwargs
    assert kwargs["action"] == "policy_blocked"
    assert kwargs["payload_extra"] == {
        "blocks": ["force_push_disallowed"],
        "requires_confirmation": ["protected_branch"],
        "confirmed_reasons": [],
    }
    fake_dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_audit_fires_on_confirmations_missing_with_delta_payload() -> None:
    """Missing-confirmations path → ``record_audit(action=
    'confirmations_missing', payload_extra={requires_confirmation,
    missing, confirmed_reasons})``.  ``missing`` is the delta only —
    matches the audit query "which reasons did the operator skip?"."""
    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=True),
    )
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(
        allowed=True,
        requires_confirmation=(
            PolicyReason.PROTECTED_BRANCH,
            PolicyReason.REQUIRES_APPROVALS,
        ),
    ))
    fake_dispatch = AsyncMock(return_value=_ok_push())
    fake_audit = AsyncMock(return_value=None)

    with pytest.raises(PolicyConfirmationsMissingError):
        await push_for_task(
            user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
            branch="main", force_push=False,
            confirmed_reasons=("protected_branch",),  # only one of two
            provider="github", provider_repo_id="acme/alpha", remote="origin",
            fetch_protection=fake_fetch,
            resolve_forge_login=fake_resolve,
            evaluator=evaluator,  # type: ignore[arg-type]
            dispatch=fake_dispatch,
            record_audit=fake_audit,
        )

    fake_audit.assert_awaited_once()
    assert fake_audit.await_args is not None
    kwargs = fake_audit.await_args.kwargs
    assert kwargs["action"] == "confirmations_missing"
    assert kwargs["payload_extra"] == {
        "requires_confirmation": ["protected_branch", "requires_approvals"],
        "missing": ["requires_approvals"],  # delta — only the unticked one
        "confirmed_reasons": ["protected_branch"],
    }
    fake_dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_audit_fires_on_dispatch_failed_with_error_payload() -> None:
    """Dispatch failure path → ``record_audit(action='dispatch_failed',
    payload_extra={error})``.  Captures the canonical agent-side
    diagnostic (``"git push failed (exit N): …"`` / credential mint
    failure) verbatim for ops triage."""
    from rag_service.dispatch_push import PushDispatchError

    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=False),
    )
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(allowed=True))
    fake_dispatch = AsyncMock(side_effect=PushDispatchError(
        "git push failed (exit 1): rejected (non-fast-forward)",
    ))
    fake_audit = AsyncMock(return_value=None)

    with pytest.raises(PushDispatchError):
        await push_for_task(
            user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
            branch="main", force_push=False, confirmed_reasons=(),
            provider="github", provider_repo_id="acme/alpha", remote="origin",
            fetch_protection=fake_fetch,
            resolve_forge_login=fake_resolve,
            evaluator=evaluator,  # type: ignore[arg-type]
            dispatch=fake_dispatch,
            record_audit=fake_audit,
        )

    fake_audit.assert_awaited_once()
    assert fake_audit.await_args is not None
    kwargs = fake_audit.await_args.kwargs
    assert kwargs["action"] == "dispatch_failed"
    assert kwargs["payload_extra"] == {
        "error": "git push failed (exit 1): rejected (non-fast-forward)",
    }


@pytest.mark.asyncio
async def test_audit_fires_before_exception_re_raises() -> None:
    """Critical invariant: the audit row must exist BEFORE the typed
    exception bubbles to the operator.  If the operator's WS connection
    drops between FAILED_PRECONDITION and the retry, the policy
    decision is still captured for post-hoc review."""
    call_order: list[str] = []

    async def fake_audit(**_: object) -> None:
        call_order.append("audit")

    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=True, allows_force_push=False),
    )
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(
        allowed=False,
        requires_confirmation=(PolicyReason.PROTECTED_BRANCH,),
        blocks=(PolicyReason.FORCE_PUSH_DISALLOWED,),
    ))

    raised = False
    try:
        await push_for_task(
            user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
            branch="main", force_push=True, confirmed_reasons=(),
            provider="github", provider_repo_id="acme/alpha", remote="origin",
            fetch_protection=fake_fetch,
            resolve_forge_login=fake_resolve,
            evaluator=evaluator,  # type: ignore[arg-type]
            record_audit=fake_audit,
        )
    except PolicyBlockedError:
        raised = True
        call_order.append("raise")

    assert raised
    # Audit MUST land before the raise reaches the caller.
    assert call_order == ["audit", "raise"]


@pytest.mark.asyncio
async def test_audit_writer_raise_propagates_as_programmer_bug() -> None:
    """If the writer itself raises (shouldn't happen —
    ``record_push_audit`` swallows everything per its best-effort
    contract — but defence-in-depth), the glue propagates the audit
    exception unchanged.  Currently we treat audit raise as a
    programmer bug rather than silently shadow it; if ops later
    decides "audit must NEVER affect push outcome", wrap _emit_audit
    in try/except, but that would silently swallow real bugs in the
    audit code."""
    async def angry_audit(**_: object) -> None:
        raise RuntimeError("audit subsystem buggy")

    fake_fetch = AsyncMock(
        return_value=ForgeBranchProtection(protected=True, allows_force_push=False),
    )
    fake_resolve = AsyncMock(return_value="alice")
    evaluator = _RecordingEvaluator(PolicyDecision(
        allowed=False,
        blocks=(PolicyReason.FORCE_PUSH_DISALLOWED,),
    ))

    with pytest.raises(RuntimeError, match="audit subsystem buggy"):
        await push_for_task(
            user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
            branch="main", force_push=True, confirmed_reasons=(),
            provider="github", provider_repo_id="acme/alpha", remote="origin",
            fetch_protection=fake_fetch,
            resolve_forge_login=fake_resolve,
            evaluator=evaluator,  # type: ignore[arg-type]
            record_audit=angry_audit,
        )


@pytest.mark.asyncio
async def test_smell_delta_gate_blocks_before_fetch_protection() -> None:
    """T-WD-011 — Step 0 (smell-delta) fires BEFORE Step 1
    (fetch_protection).  A critical smell short-circuits the push chain
    and the audit row lands with the structured payload."""
    from rag_service.smell_delta_gate import (
        SmellDeltaDecision,
        SmellDeltaViolation,
        SmellDeltaViolationError,
    )

    call_order: list[str] = []

    async def fake_smell_check(*, task_id: str) -> SmellDeltaDecision:
        call_order.append("smell_check")
        return SmellDeltaDecision(violations=(
            SmellDeltaViolation(
                smell_type="god_class", severity="critical",
                description="too big", file_path="src/foo.py",
                entity_fqn="proj::module/src.foo",
            ),
        ))

    async def fake_fetch(**_: object) -> ForgeBranchProtection:
        call_order.append("fetch")
        return ForgeBranchProtection(protected=False)

    fake_dispatch = AsyncMock(return_value=_ok_push())
    audit_records: list[dict[str, object]] = []

    async def fake_audit(**kwargs: object) -> None:
        audit_records.append(kwargs)

    with pytest.raises(SmellDeltaViolationError) as exc_info:
        await push_for_task(
            user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
            branch="main", force_push=False, confirmed_reasons=(),
            provider="github", provider_repo_id="acme/alpha", remote="origin",
            fetch_protection=fake_fetch,
            resolve_forge_login=AsyncMock(return_value=""),
            evaluator=_RecordingEvaluator(PolicyDecision(allowed=True)),  # type: ignore[arg-type]
            dispatch=fake_dispatch,
            record_audit=fake_audit,
            smell_delta_check=fake_smell_check,
        )

    # Step ordering: smell → (raise).  fetch_protection never ran;
    # dispatch never ran.
    assert call_order == ["smell_check"]
    fake_dispatch.assert_not_awaited()

    # Audit row landed with the structured payload.
    actions = [r["action"] for r in audit_records]
    assert "smell_delta_violation" in actions
    smell_row = next(
        r for r in audit_records if r["action"] == "smell_delta_violation"
    )
    payload = smell_row.get("payload_extra") or {}
    assert isinstance(payload, dict)
    assert payload["violations"][0]["smell_type"] == "god_class"
    # Exception propagates the structured tuple.
    assert exc_info.value.violations[0].smell_type == "god_class"


@pytest.mark.asyncio
async def test_smell_delta_gate_clean_passes_through() -> None:
    """T-WD-011 — empty smell decision lets the push proceed."""
    from rag_service.smell_delta_gate import SmellDeltaDecision

    async def fake_smell_check(**_: object) -> SmellDeltaDecision:
        return SmellDeltaDecision(violations=())

    fake_fetch = AsyncMock(return_value=ForgeBranchProtection(protected=False))
    fake_dispatch = AsyncMock(return_value=_ok_push())

    result = await push_for_task(
        user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
        branch="main", force_push=False, confirmed_reasons=(),
        provider="github", provider_repo_id="acme/alpha", remote="origin",
        fetch_protection=fake_fetch,
        resolve_forge_login=AsyncMock(return_value=""),
        evaluator=_RecordingEvaluator(PolicyDecision(allowed=True)),  # type: ignore[arg-type]
        dispatch=fake_dispatch,
        record_audit=AsyncMock(),
        smell_delta_check=fake_smell_check,
    )
    assert isinstance(result, PushResult)
    fake_dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_default_audit_writer_used_when_none_supplied() -> None:
    """No ``record_audit`` injected → the glue points at the real
    :func:`record_push_audit` writer, which silently falls through
    when state-service is unreachable (best-effort).  Smoke-check
    via successful happy path: the push lands, the writer's
    background swallow doesn't break anything."""
    fake_fetch = AsyncMock(return_value=ForgeBranchProtection(protected=False))
    fake_resolve = AsyncMock(return_value="")
    evaluator = _RecordingEvaluator(PolicyDecision(allowed=True))
    fake_dispatch = AsyncMock(return_value=_ok_push())

    # Pin a no-op smell stub so the test doesn't depend on grpclib's
    # connect-refused timing for the default task-workspace fetch.  The
    # intent here is to exercise the default RECORD_AUDIT writer, not
    # the gate fetch.
    from rag_service.smell_delta_gate import SmellDeltaDecision

    async def noop_smell(*, task_id: str) -> SmellDeltaDecision:
        return SmellDeltaDecision(violations=())

    result = await push_for_task(
        user_id="u-1", project_id="proj-1", task_id="t-1", vm_id="vm-1",
        branch="main", force_push=False, confirmed_reasons=(),
        provider="github", provider_repo_id="acme/alpha", remote="origin",
        fetch_protection=fake_fetch,
        resolve_forge_login=fake_resolve,
        evaluator=evaluator,  # type: ignore[arg-type]
        dispatch=fake_dispatch,
        smell_delta_check=noop_smell,
        # NO record_audit → real record_push_audit fires (its
        # state-service connect fails → swallowed → push still
        # succeeds).
    )
    assert isinstance(result, PushResult)
    fake_dispatch.assert_awaited_once()


# ---------------------------------------------------------------------------
# Post-push diff invalidation
#
# A push moves the REMOTE, not the working tree. The diff cache key is
# ``task_id + head_sha + wt_hash`` and none of the three changes, so without an
# explicit eviction the cached body keeps its pre-push ``commits_ahead`` and
# per-commit ``pushed`` flags for the whole TTL — the panel goes on saying
# "3 commits not on origin" right after a successful push, and a stale number
# is indistinguishable from a live one.
# ---------------------------------------------------------------------------


def _push_kwargs() -> dict[str, object]:
    return {
        "user_id": "u-1", "project_id": "proj-1", "task_id": "t-1",
        "vm_id": "vm-1", "branch": "main", "force_push": False,
        "confirmed_reasons": (), "provider": "github",
        "provider_repo_id": "acme/alpha", "remote": "origin",
        "fetch_protection": AsyncMock(
            return_value=ForgeBranchProtection(protected=False),
        ),
        "resolve_forge_login": AsyncMock(return_value="alice"),
        "evaluator": _RecordingEvaluator(PolicyDecision(allowed=True)),
        "dispatch": AsyncMock(return_value=_ok_push()),
    }


@pytest.mark.asyncio
async def test_successful_push_evicts_the_cached_diff() -> None:
    evicted: list[str] = []

    async def _invalidate(task_id: str) -> bool:
        evicted.append(task_id)
        return True

    await push_for_task(**_push_kwargs(), invalidate_diff=_invalidate)  # type: ignore[arg-type]

    assert evicted == ["t-1"]


@pytest.mark.asyncio
async def test_a_blocked_push_evicts_nothing() -> None:
    """The FALSE branch, which matters on its own.

    Nothing reached the remote, so nothing about the cache is stale. An
    eviction here would be a pointless round-trip AND would make the two
    cases indistinguishable when diagnosing a stale badge later.
    """
    evicted: list[str] = []

    async def _invalidate(task_id: str) -> bool:
        evicted.append(task_id)
        return True

    kwargs = _push_kwargs()
    kwargs["evaluator"] = _RecordingEvaluator(
        PolicyDecision(allowed=False, blocks=(PolicyReason.PROTECTED_BRANCH,)),
    )
    with pytest.raises(PolicyBlockedError):
        await push_for_task(**kwargs, invalidate_diff=_invalidate)  # type: ignore[arg-type]

    assert evicted == []


@pytest.mark.asyncio
async def test_eviction_failure_does_not_fail_the_push() -> None:
    """The push ALREADY landed; reporting it as failed would be worse.

    An operator told "push failed" pushes again. A stale badge only
    misinforms until the TTL expires. The smaller harm wins, deliberately.
    """

    async def _invalidate(task_id: str) -> bool:
        msg = "task-workspace-service is down"
        raise RuntimeError(msg)

    result = await push_for_task(**_push_kwargs(), invalidate_diff=_invalidate)  # type: ignore[arg-type]

    assert isinstance(result, PushResult)



@pytest.mark.asyncio
async def test_a_push_whose_rules_were_not_shown_lands_and_carries_why() -> None:
    """ADR-213: the forge enforces rules this connection may not read. The push goes, and the
    sentence travels with its result and into the audit row — the person and the administrator
    both learn that Council judged nothing on this branch."""
    blind = (
        "Bitbucket did not show this connection the branch's restrictions (HTTP 403; reading them "
        "takes repository admin) — Bitbucket enforces them when the push arrives"
    )
    kwargs = _push_kwargs()
    kwargs["fetch_protection"] = AsyncMock(
        return_value=ForgeBranchProtection(protected=False, unreadable_because=blind),
    )
    kwargs["evaluator"] = PushPolicyEvaluator()
    audit = AsyncMock(return_value=None)
    kwargs["record_audit"] = audit
    kwargs["invalidate_diff"] = AsyncMock(return_value=None)

    result = await push_for_task(**kwargs)  # type: ignore[arg-type]

    assert result.pushed_sha == _ok_push().pushed_sha
    assert result.protection_unreadable_because == blind
    assert audit.await_args is not None
    assert audit.await_args.kwargs["payload_extra"]["protection_unreadable_because"] == blind
