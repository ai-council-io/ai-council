"""Council-side policy-aware push orchestration (T8.3.4.b.2.b.1 + T8.3.4.c.2).

Sequential glue chain mirroring :mod:`suggest_commit_message_for_task`:

  0. **Pre-MR critical-smell gate** (T-WD-011, ADR-034).  Runs
     :func:`evaluate_smell_delta` against the task workspace; raises
     :class:`SmellDeltaViolationError` if any critical smell fired on
     the diff.  Fail-open on enrichment failure.
  1. **Fetch fresh branch protection** via :func:`fetch_branch_protection`
     (T8.3.4.b.2.a). NO cache on this path per T8.3 architecture §E.
  2. **Resolve the actor's forge_login** via the injected resolver.
     The default returns ``""`` per T8.3.4.a's conservative-on-
     uncertainty contract — the evaluator's allow-list checks then
     surface ``ALLOWED_PUSHERS_RESTRICTED`` so the operator confirms
     authorisation rather than being silently permitted.  When state-
     service grows a forge_login column (separate task), we inject a
     real resolver here without touching the policy layer.
  3. **Evaluate** via :class:`PushPolicyEvaluator` (T8.3.4.a).  If
     ``decision.blocks`` is non-empty: raise :class:`PolicyBlockedError`.
     Else if ``set(decision.requires_confirmation) -
     set(confirmed_reasons)`` is non-empty: raise
     :class:`PolicyConfirmationsMissingError`.  Else dispatch via T8.3.2
     Push (:func:`dispatch_push`) and return the :class:`PushResult`.

A historical Step 0 enforced must-convention acknowledgement
(T-WD-012, 2026-05-03 redesign).  It was removed once conventions
were demoted to advisory — ``binding_conditions`` only express where
a convention applies, not whether the diff broke it, so the gate had
nothing honest to block on.  Conventions now surface only via the
admin conventions page and the MCP ``check_diff_conventions`` tool.

Each step is a separate injection point so the unit tests can mock
them independently.  Production defaults wire the real module-level
functions.

Audit logging (T8.3.4.c.2)
---------------------------

Every terminal point fires one ``audit_log`` row via
:func:`record_push_audit` BEFORE the result returns / the typed
exception re-raises.  Four canonical actions covering the four
exit paths:

* Allow → ``"pushed"`` with ``{pushed_sha, remote_ref}`` payload.
* :class:`PolicyBlockedError` → ``"policy_blocked"`` with
  ``{blocks, requires_confirmation, confirmed_reasons}`` payload.
* :class:`PolicyConfirmationsMissingError` → ``"confirmations_missing"``
  with ``{requires_confirmation, missing, confirmed_reasons}`` payload.
* :class:`PushDispatchError` → ``"dispatch_failed"`` with
  ``{error}`` payload.

Audit firing is best-effort (the writer's own contract): a state-
service outage cannot block the push flow.  A typed exception still
re-raises after the audit attempt — the row exists even if the
operator's connection drops between FAILED_PRECONDITION and the
retry, so post-hoc review can reconstruct the policy decision.

Failure-mode pass-through
-------------------------

The glue owns no domain logic — every error category passes through
unchanged so the api-gateway endpoint (T8.3.4.b.2.b.2 servicer →
T8.3.5 api-gateway) can map distinct categories to distinct HTTP
statuses:

* ``BranchProtectionFetchError`` → ``UNAVAILABLE`` (forge / transport)
* ``ValueError`` from validation → ``INVALID_ARGUMENT`` (caller bug)
* ``PolicyBlockedError`` / ``PolicyConfirmationsMissingError`` →
  ``FAILED_PRECONDITION`` with reason codes in details
* ``PushDispatchError`` → ``UNAVAILABLE`` (agent / transport / forge
  reject — operator clicks retry)
* ``PushDispatchPermanentError`` (its subclass) → ``FAILED_PRECONDITION``
  → 409: the agent reached the remote over SSH, so retrying is futile.
  It is a subclass on purpose — the audit row stays ``dispatch_failed``
  and the ``except PushDispatchError`` audit branch below still catches
  it before it re-raises.

Fail-fast on each step: if a step raises, none of the subsequent
steps run.  In particular, ``dispatch_push`` is **never called** when
the policy gate raises — the agent never sees a push request that
violated policy.
"""
from __future__ import annotations

import dataclasses
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from ai_council_proto.ai_council.forge.v1 import ForgeBranchProtection

from rag_service.dispatch_push import (
    PushDispatchError,
    PushResult,
    dispatch_push,
)
from rag_service.fetch_branch_protection import (
    fetch_branch_protection,
)
from rag_service.invalidate_task_diff import invalidate_task_diff
from rag_service.push_audit import (
    PushAuditAction,
    record_push_audit,
)
from rag_service.push_policy import (
    PolicyBlockedError,
    PolicyConfirmationsMissingError,
    PolicyDecision,
    PolicyReason,
    PushActor,
    PushIntent,
    PushPolicyEvaluator,
)
from rag_service.smell_delta_gate import (
    SmellDeltaDecision,
    SmellDeltaViolationError,
    evaluate_smell_delta,
)

# Type aliases for the four injection points.  Kept narrow so test
# fakes don't need to match the full implementation's signature — only
# the kwargs the glue actually passes in.
_FetchProtection = Callable[..., Awaitable[ForgeBranchProtection]]
_ResolveForgeLogin = Callable[[str], Awaitable[str]]
logger = logging.getLogger(__name__)

_Dispatch = Callable[..., Awaitable[PushResult]]
_RecordAudit = Callable[..., Awaitable[None]]
# T-WD-011 — pre-MR critical-smell gate.  Default threshold is
# ``critical`` (the only level that's rare enough to merit blocking
# the push).
_EvaluateSmellDelta = Callable[..., Awaitable[Any]]


async def _default_resolve_forge_login(_user_id: str) -> str:
    """Default resolver — returns empty string per T8.3.4.a's
    conservative-on-uncertainty contract.

    state-service today does not carry a per-user forge_login column,
    so we cannot prove user → login mapping without an extra forge
    round-trip.  The evaluator then conservatively flags
    ``ALLOWED_PUSHERS_RESTRICTED`` if the protection has any pusher
    restrictions, prompting the operator for an explicit confirmation.

    When the schema grows the column (or we add a forge-side `/user`
    cache), inject a real resolver via the ``resolve_forge_login``
    parameter — the policy layer doesn't need to change.
    """
    return ""


def _reason_codes(reasons: tuple[PolicyReason, ...]) -> list[str]:
    """Extract stable string codes from a tuple of PolicyReason.

    Audit_log payloads carry the wire-stable codes (e.g.
    ``"protected_branch"``) rather than the StrEnum identity, so a
    future schema change to PolicyReason values would surface as a
    diff in the audit history rather than a silent reinterpretation.
    """
    return [r.value for r in reasons]


async def push_for_task(  # noqa: PLR0913 — the glue's own contract is wide
    *,
    user_id: str,
    project_id: str,
    task_id: str,
    vm_id: str,
    branch: str,
    force_push: bool,
    confirmed_reasons: tuple[str, ...],
    provider: str,
    provider_repo_id: str,
    remote: str,
    repo_name: str = "",
    fetch_protection: _FetchProtection | None = None,
    resolve_forge_login: _ResolveForgeLogin | None = None,
    evaluator: PushPolicyEvaluator | None = None,
    dispatch: _Dispatch | None = None,
    invalidate_diff: Callable[[str], Awaitable[bool]] | None = None,
    record_audit: _RecordAudit | None = None,
    smell_delta_check: _EvaluateSmellDelta | None = None,
) -> PushResult:
    """Run the policy-aware push orchestration end-to-end.

    Args:
        user_id: Council session user invoking the push.
        project_id: AI Council project id (the task's parent project).
            Threaded onto the audit row so project-scoped audit views
            don't have to join through the task table.
        task_id: Task whose stand directory the agent should push.
        vm_id: Target VM (agent's ``vm_id`` JWT claim).
        branch: Local branch name to push.  Maps 1:1 to remote ref
            ``refs/heads/<branch>`` per T8.3.2.
        force_push: Operator's explicit force-push flag.  Forwarded
            to the evaluator as part of :class:`PushIntent`.
        confirmed_reasons: Reason **string codes** the operator has
            ticked in the UI confirmation modal.  Compared against
            ``decision.requires_confirmation`` to detect missing ticks.
            Empty tuple means "no confirmations supplied yet".
        provider: ``"gitlab"`` or ``"github"``.
        provider_repo_id: Forge-side repo id.
        remote: Git remote name (typically ``origin``).
        fetch_protection / resolve_forge_login / evaluator / dispatch /
            record_audit: Test injection points.  Default to the real
            functions / an empty :class:`PushPolicyEvaluator`.

    Returns:
        :class:`PushResult` from the agent's successful push (sha +
        remote ref).

    Raises:
        BranchProtectionFetchError: forge unreachable / failed.
        ValueError: caller validation failed (any required field
            empty).
        PolicyBlockedError: at least one BLOCK reason fired.
        PolicyConfirmationsMissingError: operator hasn't ticked every
            ``requires_confirmation`` reason.
        PushDispatchError: agent dispatch / push subprocess failed.
    """
    # The fetch helper validates its own inputs.  Local validation
    # here covers fields the fetch helper doesn't see (vm_id, task_id,
    # remote) — fail-fast before the gRPC round-trip.
    if not vm_id:
        msg = "vm_id is required"
        raise ValueError(msg)
    if not task_id:
        msg = "task_id is required"
        raise ValueError(msg)
    if not remote:
        msg = "remote is required"
        raise ValueError(msg)

    audit = record_audit or record_push_audit

    # Step 0 — pre-MR critical-smell gate (T-WD-011, ADR-034).
    # Default threshold is ``critical``; legacy code surfaces medium/
    # high smells in volume and blocking on those would be the wrong
    # UX trade-off.  The gate is fail-open on enrichment failure so
    # transient task-workspace outages do not lock operators out of
    # pushing.  No bypass flag — smells are structural defects, not
    # user-defined rules, so "override" has no defensible semantics.
    #
    # Historical note: an earlier draft also ran a must-convention
    # acknowledgement gate here (T-WD-012, 2026-05-03 redesign).  It
    # was removed once must-conventions were demoted to advisory —
    # ``binding_conditions`` only express where a convention applies,
    # not whether the diff broke it, so the gate had nothing honest to
    # block on and the forced acknowledgement modal fired on every
    # clean diff.  Conventions now surface only via the admin
    # conventions page; push is unaffected by them.
    do_smell = smell_delta_check or evaluate_smell_delta
    smell_decision = await do_smell(task_id=task_id)
    if smell_decision.blocks:
        await _emit_audit(
            audit,
            user_id=user_id, project_id=project_id, task_id=task_id,
            branch=branch, force_push=force_push,
            action="smell_delta_violation",
            payload_extra=_smell_violation_payload(smell_decision),
        )
        raise SmellDeltaViolationError(smell_decision.violations)

    # Step 1 — fresh branch protection.
    fetch = fetch_protection or fetch_branch_protection
    protection = await fetch(
        user_id=user_id,
        provider=provider,
        provider_repo_id=provider_repo_id,
        branch=branch,
    )

    # Step 2 — resolve forge login (or fall back to empty).
    resolve = resolve_forge_login or _default_resolve_forge_login
    forge_login = await resolve(user_id)

    # Step 3 — evaluate.  Audit fires AFTER the typed exception is
    # constructed and BEFORE it's re-raised so the row exists even if
    # the operator's connection drops between FAILED_PRECONDITION and
    # the retry.  The audit writer is best-effort — failures swallowed
    # by record_push_audit don't block the re-raise.
    actor = PushActor(user_id=user_id, forge_login=forge_login)
    intent = PushIntent(branch=branch, force_push=force_push)
    decision = (evaluator or PushPolicyEvaluator()).evaluate(
        protection, intent, actor,
    )
    if decision.blocks:
        await _emit_audit(
            audit, user_id=user_id, project_id=project_id, task_id=task_id,
            branch=branch, force_push=force_push, action="policy_blocked",
            payload_extra=_blocked_payload(decision, confirmed_reasons),
        )
        raise PolicyBlockedError(decision.blocks)

    confirmed_set = set(confirmed_reasons)
    missing = tuple(
        reason for reason in decision.requires_confirmation
        if reason.value not in confirmed_set
    )
    if missing:
        await _emit_audit(
            audit, user_id=user_id, project_id=project_id, task_id=task_id,
            branch=branch, force_push=force_push,
            action="confirmations_missing",
            payload_extra=_missing_payload(decision, missing, confirmed_reasons),
        )
        raise PolicyConfirmationsMissingError(missing)

    # All gates passed — dispatch.  Audit fires AFTER dispatch
    # completes, with success or failure recorded distinctly.
    do_dispatch = dispatch or dispatch_push
    try:
        result = await do_dispatch(
            vm_id=vm_id,
            task_id=task_id,
            remote=remote,
            branch=branch,
            provider=provider,
            provider_repo_id=provider_repo_id,
            repo_name=repo_name,
        )
    except PushDispatchError as exc:
        await _emit_audit(
            audit, user_id=user_id, project_id=project_id, task_id=task_id,
            branch=branch, force_push=force_push, action="dispatch_failed",
            payload_extra={"error": str(exc)},
        )
        raise

    await _emit_audit(
        audit, user_id=user_id, project_id=project_id, task_id=task_id,
        branch=branch, force_push=force_push, action="pushed",
        payload_extra={
            "pushed_sha": result.pushed_sha, "remote_ref": result.remote_ref,
            "protection_unreadable_because": decision.unreadable_because,
        },
    )

    # The push moved the REMOTE, not the working tree — so the diff cache key
    # (task_id + head_sha + wt_hash) is unchanged and the cached body would go
    # on reporting the pre-push unpushed count for the whole TTL. Evict here,
    # where we know the remote moved. Best-effort by construction: the push
    # already landed and must not be reported as failed. See the module
    # docstring of ``invalidate_task_diff``.
    invalidate = invalidate_diff or invalidate_task_diff
    try:
        await invalidate(task_id)
    except Exception:
        # The push has ALREADY landed. Turning a successful push into a
        # reported failure is the worse lie: an operator told "push failed"
        # pushes again, while a stale badge only misinforms until the TTL.
        # The guarantee lives HERE, at the seam, so it holds for whatever
        # implementation is injected — not only for the default one.
        logger.warning(
            "post-push diff invalidation failed for task=%s — the unpushed "
            "count may read stale until the cache TTL expires",
            task_id,
            exc_info=True,
        )

    return dataclasses.replace(result, protection_unreadable_because=decision.unreadable_because)


# ---------------------------------------------------------------------------
# Audit payload builders + emit helper
# ---------------------------------------------------------------------------


def _blocked_payload(
    decision: PolicyDecision,
    confirmed_reasons: tuple[str, ...],
) -> dict[str, Any]:
    """Payload for the ``policy_blocked`` audit row.

    Carries every reason set the operator (and ops triage) needs to
    reconstruct why the push was refused.  ``confirmed_reasons`` is
    captured even though the BLOCK gate fires regardless of
    confirmations — it documents what the operator HAD ticked at the
    time, useful for "did they understand the violation?" review.
    """
    return {
        "blocks": _reason_codes(decision.blocks),
        "requires_confirmation": _reason_codes(decision.requires_confirmation),
        "confirmed_reasons": list(confirmed_reasons),
    }


def _smell_violation_payload(decision: SmellDeltaDecision) -> dict[str, Any]:
    """Payload for the ``smell_delta_violation`` audit row (T-WD-011)."""
    return {
        "violations": [
            {
                "smell_type": v.smell_type,
                "severity": v.severity,
                "description": v.description,
                "file_path": v.file_path,
                "entity_fqn": v.entity_fqn,
            }
            for v in decision.violations
        ],
    }


def _missing_payload(
    decision: PolicyDecision,
    missing: tuple[PolicyReason, ...],
    confirmed_reasons: tuple[str, ...],
) -> dict[str, Any]:
    """Payload for the ``confirmations_missing`` audit row.

    ``missing`` is the **delta** between requires_confirmation and
    confirmed_reasons — captured separately so an audit query can
    answer "which reasons did the operator skip?" without recomputing.
    """
    return {
        "requires_confirmation": _reason_codes(decision.requires_confirmation),
        "missing": _reason_codes(missing),
        "confirmed_reasons": list(confirmed_reasons),
    }


async def _emit_audit(
    record_audit: _RecordAudit,
    *,
    user_id: str,
    project_id: str,
    task_id: str,
    branch: str,
    force_push: bool,
    action: PushAuditAction,
    payload_extra: dict[str, Any],
) -> None:
    """Thin keyword-binding helper around ``record_audit``.

    Centralises the structural-fields invariant (every push audit row
    carries the same identity envelope) so the call sites at the four
    terminal points only have to vary ``action`` + ``payload_extra``.
    The writer's own best-effort discipline means this never raises,
    so callers can forward the original exception immediately after.
    """
    await record_audit(
        user_id=user_id,
        project_id=project_id,
        task_id=task_id,
        branch=branch,
        force_push=force_push,
        action=action,
        payload_extra=payload_extra,
    )


__all__ = ["push_for_task"]
