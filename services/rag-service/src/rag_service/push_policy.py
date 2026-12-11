"""``PushPolicyEvaluator`` — pure policy gate over forge branch protection.

T8.3.4.a, ADR-024 §4 (Gitpod / Coder push delegation pattern).

This module is **pure**: no I/O, no logging, no framework integration.
The evaluator takes a snapshot of forge branch-protection state plus the
push intent and the actor identity, and returns a ``PolicyDecision``
that the rag-service ``PushForTask`` RPC (T8.3.4.b) consumes to allow,
require confirmation, or block the push.

Design constraints:

* **Stateless** — every call computes from inputs.  The cached UI hint
  (T8.3.5) and the server-side evaluation share the same evaluator;
  putting state inside it would defeat the "fresh check" guarantee on
  the security-critical path.
* **Deterministic** — same inputs → same `PolicyDecision`.  Tuple
  ordering of reasons is stable (insertion order via the documented
  evaluation steps), which lets the audit_log entries from T8.3.4.c be
  byte-identical for byte-identical inputs.
* **Lossless reason set** — every reason that contributed to the
  decision is surfaced.  The UI doesn't need to re-evaluate to render
  per-reason confirm checkboxes; it consumes the reasons we ship.

The evaluator consumes the proto :class:`ForgeBranchProtection` (rather
than redefining a local dataclass) because:

1. rag-service already imports forge proto types in ``dispatch_*``
   helpers — same pattern, no new boundary.
2. The proto dataclass is the wire shape coming back from
   ``forge.GetBranchProtection`` (T8.3.3); avoiding a second dataclass
   keeps the translation seam at one place (the RPC handler in
   T8.3.4.b just forwards the response field).
3. Future fields on ``ForgeBranchProtection`` (proto field 7+ per the
   T8.3.3 reservation) flow into the evaluator without churning a
   parallel local schema.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from ai_council_proto.ai_council.forge.v1 import (
    ForgeBranchProtection,
)


class PolicyReason(StrEnum):
    """Distinct reason codes the UI surfaces as per-reason checkboxes.

    String values are stable identifiers — the UI keys translation
    strings off them, the audit_log persists them verbatim, and the
    api-gateway round-trips them in the request body's
    ``confirmed_reasons`` list.

    Adding a reason: append a new member with a stable lowercase
    snake-case value.  Never repurpose an existing value — old audit
    rows would silently change meaning.  Removing a reason needs a
    schema migration of the audit_log + UI translation files.
    """

    PROTECTED_BRANCH = "protected_branch"
    REQUIRES_APPROVALS = "requires_approvals"
    REQUIRED_STATUS_CHECKS = "required_status_checks"
    ALLOWED_PUSHERS_RESTRICTED = "allowed_pushers_restricted"
    FORCE_PUSH_DISALLOWED = "force_push_disallowed"
    FORCE_PUSH_USER_RESTRICTED = "force_push_user_restricted"


@dataclass(frozen=True, slots=True)
class PushIntent:
    """What the operator is asking the agent to do.

    ``branch`` is the destination (the local branch maps 1:1 to the
    remote ref ``refs/heads/<branch>`` per T8.3.2's wire contract).
    ``force_push`` is the operator's explicit override flag — surfaces
    the destructive nature of the action so the policy can require an
    extra confirmation even on otherwise-allowed branches.
    """

    branch: str
    force_push: bool = False


@dataclass(frozen=True, slots=True)
class PushActor:
    """Identity attempting the push.

    ``user_id`` is the Council session user (the developer who clicked
    Push in the UI).  ``forge_login`` is the provider-side login the
    forge will see (e.g. the GitHub login or GitLab username) — used
    to evaluate ``allowed_pushers`` membership when the protection
    rules carry a ``user:<login>`` whitelist.

    ``forge_login`` may be empty when the rag-service hasn't yet
    resolved the forge identity for the actor — in that case the
    evaluator conservatively flags ``ALLOWED_PUSHERS_RESTRICTED`` if
    the protection has any pusher restrictions, since we cannot prove
    the actor is in the allow list.
    """

    user_id: str
    forge_login: str = ""


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """Outcome of a single ``PushPolicyEvaluator.evaluate(...)`` call.

    Three categories carried on every decision:

    * ``allowed`` — True iff no reason landed in ``blocks`` (i.e. the
      push is permitted given confirmations are obtained).
    * ``requires_confirmation`` — reasons the UI surfaces as
      checkboxes; the operator must tick all of them to proceed.
      Empty when the push is unconditionally allowed (unprotected
      branch, no force-push request).
    * ``blocks`` — reasons that cannot be confirmed away (forge-side
      "force push disallowed" rule).  When non-empty, ``allowed`` is
      False regardless of ``requires_confirmation``.

    Tuples (not lists) so the dataclass is hashable + immutable.
    Reason ordering follows :meth:`PushPolicyEvaluator.evaluate`'s
    documented evaluation order — deterministic across runs.
    """

    allowed: bool
    requires_confirmation: tuple[PolicyReason, ...] = ()
    blocks: tuple[PolicyReason, ...] = ()
    #: The forge's sentence for rules it did not show this connection (ADR-213), carried as the
    #: forge wrote it. Not a reason: no checkbox can vouch for rules nobody could read, and the
    #: forge enforces them when the push arrives.
    unreadable_because: str = ""

    def reason_codes(self) -> tuple[str, ...]:
        """All reasons (confirm + blocks) as their stable string codes.

        Useful for audit_log serialisation — one column carrying the
        full set rather than two parallel columns that could go out of
        sync.  Order: ``requires_confirmation`` first, ``blocks``
        second, mirroring the human reading order in the UI modal
        (top: "you need to acknowledge", bottom: "this is blocked").
        """
        return tuple(r.value for r in self.requires_confirmation) + tuple(
            r.value for r in self.blocks
        )


# ---------------------------------------------------------------------------
# Policy violation exceptions (T8.3.4.b.2.b.1)
# ---------------------------------------------------------------------------
#
# These types are how the ``push_for_task`` glue surfaces a policy
# verdict to the rag-service servicer:
#
#   * ``PolicyBlocked`` — at least one reason landed in
#     ``decision.blocks``; the push cannot proceed regardless of
#     operator confirmation (forge would reject).
#   * ``PolicyConfirmationsMissing`` — every block reason cleared, but
#     the operator did not tick all the ``requires_confirmation``
#     checkboxes the policy asked for.
#
# Both carry the offending reason set as a ``tuple[PolicyReason, ...]``
# attribute so the servicer (T8.3.4.b.2.b.2) can serialise them as
# ``confirmed_reasons`` strings into the gRPC error details, where the
# UI (T8.3.5) reads them back to drive the per-reason confirm modal.
#
# Both inherit ``PushPolicyError`` for callers that want to catch any
# policy violation indiscriminately — useful for audit-log serialisers
# (T8.3.4.c) that key off "policy violation regardless of subtype".


class PushPolicyError(RuntimeError):
    """Base type for policy-violation exceptions raised by the glue.

    Carrying the offending reasons as ``self.reasons`` makes both
    subclasses usable interchangeably by callers that just need the
    reason set without caring whether it was a hard block or a missing
    confirmation.
    """

    reasons: tuple[PolicyReason, ...]


class PolicyBlockedError(PushPolicyError):
    """Push refused — at least one BLOCK reason fired.

    Cannot be confirmed away by the operator (forge would reject the
    push regardless).  The servicer maps this to
    ``FAILED_PRECONDITION`` with the reason codes in details.
    """

    def __init__(self, blocks: tuple[PolicyReason, ...]) -> None:
        codes = ", ".join(r.value for r in blocks) or "(empty)"
        super().__init__(f"push blocked by policy: {codes}")
        self.reasons = blocks


class PolicyConfirmationsMissingError(PushPolicyError):
    """Push refused — operator hasn't confirmed every required reason.

    The set carried here is the **delta** between the policy's
    ``requires_confirmation`` and the operator-supplied
    ``confirmed_reasons`` — the UI reads this back to highlight the
    unticked checkboxes specifically.  The servicer maps this to
    ``FAILED_PRECONDITION`` with the missing reason codes in details.
    """

    def __init__(self, missing: tuple[PolicyReason, ...]) -> None:
        codes = ", ".join(r.value for r in missing) or "(empty)"
        super().__init__(f"push requires confirmations: {codes}")
        self.reasons = missing


@dataclass(frozen=True, slots=True)
class PushPolicyEvaluator:
    """Stateless evaluator over ``ForgeBranchProtection`` + intent + actor.

    Construct once at startup (or per request — it's free); call
    :meth:`evaluate` per push attempt.  The evaluator does NOT cache
    protection state; the caller is responsible for fetching fresh
    protection per push (see T8.3 architecture decision §E "no cache
    on the security-critical path").

    The ``role_to_pushers`` map is the deployment-level translation
    from the operator's Council-side role (e.g. their team membership)
    to the provider-side identifiers a forge protection rule might
    grant.  Today the workspace UI doesn't surface roles, so the map
    defaults to empty — the evaluator falls through to the
    ``forge_login`` membership check only.  Reserved for future
    Council-level policies (org-wide bypass, audit-required
    confirmations).
    """

    role_to_pushers: dict[str, frozenset[str]] = field(
        default_factory=dict,
    )

    def evaluate(
        self,
        protection: ForgeBranchProtection,
        intent: PushIntent,
        actor: PushActor,
    ) -> PolicyDecision:
        """Compute the decision for one push attempt.

        Evaluation order (documented so reason ordering in
        :class:`PolicyDecision` is stable):

        1. **Unprotected** (``protection.protected is False``):
           - If ``intent.force_push`` is True, no reason is added —
             unprotected branches don't restrict force pushes by
             definition (forge accepts; nothing to ask the operator).
           - Otherwise return ``PolicyDecision(allowed=True)``.

        2. **Protected** — accumulate reasons:

           a. ``PROTECTED_BRANCH`` always added (the operator must
              acknowledge they're pushing into a protected branch).
           b. ``REQUIRES_APPROVALS`` if ``required_approvals > 0``.
           c. ``REQUIRED_STATUS_CHECKS`` if any contexts.
           d. ``ALLOWED_PUSHERS_RESTRICTED`` if ``allowed_pushers``
              is non-empty AND the actor is NOT a member.  Membership:
              direct ``user:<login>`` match OR role membership via
              :attr:`role_to_pushers`.
           e. Force-push handling when ``intent.force_push is True``:
              - If ``protection.allows_force_push is False`` → BLOCK
                via ``FORCE_PUSH_DISALLOWED``.  Cannot be confirmed
                away — the forge will reject and there's no value in
                letting the operator try.
              - If ``allows_force_push is True`` AND
                ``force_push_allowed_users`` is non-empty AND the
                actor is NOT in the list → BLOCK via
                ``FORCE_PUSH_USER_RESTRICTED``.
              - Otherwise (force-push allowed) →
                ``FORCE_PUSH_DISALLOWED`` is NOT added; the
                ``PROTECTED_BRANCH`` confirmation is enough.

        Returns ``PolicyDecision(allowed=False)`` when ``blocks`` is
        non-empty, even when ``requires_confirmation`` would otherwise
        let the push proceed.
        """
        # 1. Unprotected branches — no policy gate at all.
        if not protection.protected:
            return PolicyDecision(allowed=True, unreadable_because=protection.unreadable_because)

        # 2. Protected branch — accumulate reasons in the documented evaluation order.
        confirms: list[PolicyReason] = [PolicyReason.PROTECTED_BRANCH]
        blocks: list[PolicyReason] = []

        if protection.required_approvals > 0:
            confirms.append(PolicyReason.REQUIRES_APPROVALS)

        if protection.required_status_checks:
            confirms.append(PolicyReason.REQUIRED_STATUS_CHECKS)

        if protection.allowed_pushers and not self._actor_in_allow_list(
            allowed_pushers=tuple(protection.allowed_pushers),
            actor=actor,
        ):
            confirms.append(PolicyReason.ALLOWED_PUSHERS_RESTRICTED)

        if intent.force_push:
            if not protection.allows_force_push:
                blocks.append(PolicyReason.FORCE_PUSH_DISALLOWED)
            elif protection.force_push_allowed_users and not self._actor_in_force_push_list(
                allowed_users=tuple(protection.force_push_allowed_users),
                actor=actor,
            ):
                blocks.append(PolicyReason.FORCE_PUSH_USER_RESTRICTED)

        return PolicyDecision(
            allowed=not blocks, requires_confirmation=tuple(confirms), blocks=tuple(blocks),
            unreadable_because=protection.unreadable_because,
        )

    def _actor_in_allow_list(
        self,
        *,
        allowed_pushers: tuple[str, ...],
        actor: PushActor,
    ) -> bool:
        """Membership check against the ``allowed_pushers`` whitelist.

        Membership rules:

        * ``user:<login>`` matches when ``actor.forge_login == <login>``.
        * ``role:<label>`` matches when the role's expansion in
          :attr:`role_to_pushers` covers any pusher token in
          ``allowed_pushers`` (i.e. the role grants access via at least
          one rule the protection lists).
        * ``team:<slug>`` / ``group:<id>`` — the evaluator does not
          have membership data for these; defensively NOT a match.
          The UI surfaces ``ALLOWED_PUSHERS_RESTRICTED`` so the
          operator confirms they have authorisation; the forge enforces
          on push.

        Empty ``actor.forge_login`` cannot match ``user:<login>``
        rules; falls back to the role expansion (which may also be
        empty) — the evaluator conservatively reports NOT in list.
        """
        if not allowed_pushers:
            # No restriction: caller already short-circuited, but
            # defensive default for direct unit-test use.
            return True

        allowed_set = frozenset(allowed_pushers)

        if actor.forge_login:
            user_token = f"user:{actor.forge_login}"
            if user_token in allowed_set:
                return True

        # Role-level expansion: if any role's pushers overlap with
        # the protection's allow list, the actor (assumed to hold that
        # role at deployment level) is considered allowed.  Today the
        # ``role_to_pushers`` shape is a global bypass map; per-actor
        # role membership belongs to a future extension (see class
        # docstring).
        return any(
            role_pushers & allowed_set
            for role_pushers in self.role_to_pushers.values()
        )

    @staticmethod
    def _actor_in_force_push_list(
        *,
        allowed_users: tuple[str, ...],
        actor: PushActor,
    ) -> bool:
        """Force-push allow-list is user-only (GitHub semantic).

        GitLab does not expose a per-user force-push allow list at the
        protection-rules layer (T8.3.3 documented: ``force_push_allowed_users``
        is GitHub-only today).  When ``actor.forge_login`` is empty,
        membership cannot be proven; conservatively NOT a match — the
        evaluator emits ``FORCE_PUSH_USER_RESTRICTED`` BLOCK so the
        operator sees a clear "your forge identity isn't in the
        allow-list" signal rather than being silently permitted.
        """
        if not actor.forge_login:
            return False
        return f"user:{actor.forge_login}" in allowed_users


__all__ = [
    "PolicyBlockedError",
    "PolicyConfirmationsMissingError",
    "PolicyDecision",
    "PolicyReason",
    "PushActor",
    "PushIntent",
    "PushPolicyError",
    "PushPolicyEvaluator",
]
