"""Tests for ``PushPolicyEvaluator`` (T8.3.4.a, ADR-024 §4).

The evaluator is a pure stateless gate over forge protection state +
push intent + actor identity.  Tests exhaustively cover:

* unprotected branches (allow, no reasons)
* protected branches with each protection field driving its own reason
* force-push interaction (allowed / disallowed / user-restricted)
* allowed_pushers membership matrix (user-token match, miss, empty
  forge_login)
* deterministic reason ordering (audit-log byte-stability)
* ``PolicyDecision.reason_codes()`` flattening contract
"""
from __future__ import annotations

import pytest
from ai_council_proto.ai_council.forge.v1 import ForgeBranchProtection
from rag_service.push_policy import (
    PolicyDecision,
    PolicyReason,
    PushActor,
    PushIntent,
    PushPolicyEvaluator,
)

# ---------------------------------------------------------------------------
# Helpers — concise builders so the tests focus on the policy axes
# ---------------------------------------------------------------------------


def _alice() -> PushActor:
    return PushActor(user_id="u-1", forge_login="alice")


def _intent(branch: str = "main", force_push: bool = False) -> PushIntent:
    return PushIntent(branch=branch, force_push=force_push)


def _evaluator() -> PushPolicyEvaluator:
    """Default evaluator with no role bypass map."""
    return PushPolicyEvaluator()


# ---------------------------------------------------------------------------
# Unprotected
# ---------------------------------------------------------------------------


class TestUnprotectedBranch:
    def test_allowed_no_reasons(self) -> None:
        """``protected=False`` → allowed unconditionally, no reasons."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(protected=False),
            intent=_intent(),
            actor=_alice(),
        )
        assert decision == PolicyDecision(allowed=True)

    def test_force_push_on_unprotected_is_allowed(self) -> None:
        """Forge accepts force-pushes to unprotected branches.  No
        confirmation prompt — the operator opted in via the
        ``force_push`` flag, and there's nothing for the policy to
        gate on."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(protected=False),
            intent=_intent(force_push=True),
            actor=_alice(),
        )
        assert decision == PolicyDecision(allowed=True)


# ---------------------------------------------------------------------------
# Protected — single fields driving single reasons
# ---------------------------------------------------------------------------


class TestProtectedBranchAccumulation:
    def test_bare_protected_branch_emits_protected_reason(self) -> None:
        """Just ``protected=True`` with no other restrictions → ONE
        confirmation reason (the operator must acknowledge they're
        pushing into a protected branch)."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(protected=True),
            intent=_intent(),
            actor=_alice(),
        )
        assert decision.allowed is True
        assert decision.requires_confirmation == (PolicyReason.PROTECTED_BRANCH,)
        assert decision.blocks == ()

    def test_required_approvals_adds_reason(self) -> None:
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True, required_approvals=2,
            ),
            intent=_intent(),
            actor=_alice(),
        )
        assert decision.allowed is True
        assert decision.requires_confirmation == (
            PolicyReason.PROTECTED_BRANCH,
            PolicyReason.REQUIRES_APPROVALS,
        )

    def test_required_status_checks_adds_reason(self) -> None:
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True,
                required_status_checks=["ci/build", "ci/test"],
            ),
            intent=_intent(),
            actor=_alice(),
        )
        assert PolicyReason.REQUIRED_STATUS_CHECKS in decision.requires_confirmation

    def test_empty_status_checks_does_not_add_reason(self) -> None:
        """Empty list ≠ "checks required".  Only non-empty triggers
        the reason."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True, required_status_checks=[],
            ),
            intent=_intent(),
            actor=_alice(),
        )
        assert PolicyReason.REQUIRED_STATUS_CHECKS not in decision.requires_confirmation

    def test_zero_required_approvals_does_not_add_reason(self) -> None:
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True, required_approvals=0,
            ),
            intent=_intent(),
            actor=_alice(),
        )
        assert PolicyReason.REQUIRES_APPROVALS not in decision.requires_confirmation

    def test_full_combo_all_reasons_in_order(self) -> None:
        """Reason ordering is documented + deterministic — audit_log
        bytes for byte-identical inputs are byte-identical."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True,
                required_approvals=2,
                required_status_checks=["ci/build"],
                allowed_pushers=["user:bob"],  # alice not in list
            ),
            intent=_intent(),
            actor=_alice(),
        )
        assert decision.allowed is True
        assert decision.requires_confirmation == (
            PolicyReason.PROTECTED_BRANCH,
            PolicyReason.REQUIRES_APPROVALS,
            PolicyReason.REQUIRED_STATUS_CHECKS,
            PolicyReason.ALLOWED_PUSHERS_RESTRICTED,
        )


# ---------------------------------------------------------------------------
# allowed_pushers membership matrix
# ---------------------------------------------------------------------------


class TestAllowedPushersMembership:
    def test_actor_in_allowed_users_skips_reason(self) -> None:
        """``user:alice`` matches when actor's ``forge_login`` is alice."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True,
                allowed_pushers=["user:alice", "team:core"],
            ),
            intent=_intent(),
            actor=_alice(),
        )
        assert PolicyReason.ALLOWED_PUSHERS_RESTRICTED not in decision.requires_confirmation

    def test_actor_not_in_allowed_users_adds_reason(self) -> None:
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True,
                allowed_pushers=["user:bob", "team:core"],
            ),
            intent=_intent(),
            actor=_alice(),
        )
        assert PolicyReason.ALLOWED_PUSHERS_RESTRICTED in decision.requires_confirmation

    def test_empty_forge_login_conservative_not_match(self) -> None:
        """Cannot prove membership without forge_login → flag the
        reason so the operator sees a confirmation prompt rather than
        silently going through.  The forge will enforce on push."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True, allowed_pushers=["user:alice"],
            ),
            intent=_intent(),
            actor=PushActor(user_id="u-1", forge_login=""),
        )
        assert PolicyReason.ALLOWED_PUSHERS_RESTRICTED in decision.requires_confirmation

    def test_team_only_allow_list_yields_restriction(self) -> None:
        """Evaluator has no team-membership data — conservatively
        flags the reason for a team:-only allow list."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True, allowed_pushers=["team:core"],
            ),
            intent=_intent(),
            actor=_alice(),
        )
        assert PolicyReason.ALLOWED_PUSHERS_RESTRICTED in decision.requires_confirmation

    def test_role_bypass_map_lets_actor_through(self) -> None:
        """Deployment-level ``role_to_pushers`` map: a role's expansion
        overlapping the allow list grants access to all actors holding
        that role.  Today the workspace UI doesn't surface roles, so
        this is reserved future plumbing — but the evaluator already
        honours it for forward compat."""
        evaluator = PushPolicyEvaluator(
            role_to_pushers={
                "admin": frozenset({"user:bob", "team:core"}),
            },
        )
        decision = evaluator.evaluate(
            protection=ForgeBranchProtection(
                protected=True, allowed_pushers=["team:core"],
            ),
            intent=_intent(),
            actor=_alice(),
        )
        # team:core ∈ admin's expansion ∈ allowed_pushers — bypass.
        assert PolicyReason.ALLOWED_PUSHERS_RESTRICTED not in decision.requires_confirmation

    def test_empty_allowed_pushers_does_not_add_reason(self) -> None:
        """Empty list = "no per-pusher restriction beyond the protected
        flag".  Reason is NOT added (the bare PROTECTED_BRANCH reason
        already covers the acknowledgement)."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True, allowed_pushers=[],
            ),
            intent=_intent(),
            actor=_alice(),
        )
        assert PolicyReason.ALLOWED_PUSHERS_RESTRICTED not in decision.requires_confirmation


# ---------------------------------------------------------------------------
# Force-push semantics
# ---------------------------------------------------------------------------


class TestForcePushSemantics:
    def test_force_push_disallowed_is_block(self) -> None:
        """Forge has ``allow_force_pushes=False`` → BLOCK; cannot be
        confirmed away.  ``allowed`` is False."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True, allows_force_push=False,
            ),
            intent=_intent(force_push=True),
            actor=_alice(),
        )
        assert decision.allowed is False
        assert PolicyReason.FORCE_PUSH_DISALLOWED in decision.blocks
        # Still emits the protected-branch confirmation reason — the
        # UI shows BOTH sections (top: confirm; bottom: blocked).
        assert PolicyReason.PROTECTED_BRANCH in decision.requires_confirmation

    def test_force_push_allowed_no_extra_block(self) -> None:
        """``allows_force_push=True`` → no force-push block; the
        protected-branch confirmation is enough."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True, allows_force_push=True,
            ),
            intent=_intent(force_push=True),
            actor=_alice(),
        )
        assert decision.allowed is True
        assert decision.blocks == ()

    def test_force_push_user_restriction_blocks_when_actor_missing(self) -> None:
        """``force_push_allowed_users=[user:bob]`` + actor=alice → BLOCK
        via FORCE_PUSH_USER_RESTRICTED.  The forge would reject; the
        evaluator surfaces the reason to the operator."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True,
                allows_force_push=True,
                force_push_allowed_users=["user:bob"],
            ),
            intent=_intent(force_push=True),
            actor=_alice(),
        )
        assert decision.allowed is False
        assert decision.blocks == (PolicyReason.FORCE_PUSH_USER_RESTRICTED,)

    def test_force_push_user_restriction_allows_when_actor_present(self) -> None:
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True,
                allows_force_push=True,
                force_push_allowed_users=["user:alice"],
            ),
            intent=_intent(force_push=True),
            actor=_alice(),
        )
        assert decision.allowed is True
        assert decision.blocks == ()

    def test_force_push_user_restriction_with_empty_login_is_block(self) -> None:
        """Cannot prove forge_login → cannot prove membership in the
        force-push allow-list → conservatively BLOCK rather than
        silently permit."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True,
                allows_force_push=True,
                force_push_allowed_users=["user:alice"],
            ),
            intent=_intent(force_push=True),
            actor=PushActor(user_id="u-1", forge_login=""),
        )
        assert decision.allowed is False
        assert PolicyReason.FORCE_PUSH_USER_RESTRICTED in decision.blocks

    def test_no_force_push_intent_skips_force_push_logic(self) -> None:
        """Even with force-push restrictions on the branch, no
        force-push intent → no force-push reasons emitted."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True,
                allows_force_push=False,
                force_push_allowed_users=["user:bob"],
            ),
            intent=_intent(force_push=False),
            actor=_alice(),
        )
        assert decision.allowed is True
        for reason in decision.blocks + decision.requires_confirmation:
            assert "force_push" not in reason.value


# ---------------------------------------------------------------------------
# PolicyDecision serialisation contract
# ---------------------------------------------------------------------------


class TestPolicyDecisionReasonCodes:
    def test_reason_codes_emits_confirms_then_blocks(self) -> None:
        decision = PolicyDecision(
            allowed=False,
            requires_confirmation=(
                PolicyReason.PROTECTED_BRANCH,
                PolicyReason.REQUIRES_APPROVALS,
            ),
            blocks=(PolicyReason.FORCE_PUSH_DISALLOWED,),
        )
        assert decision.reason_codes() == (
            "protected_branch",
            "requires_approvals",
            "force_push_disallowed",
        )

    def test_reason_codes_empty_when_allowed_no_reasons(self) -> None:
        assert PolicyDecision(allowed=True).reason_codes() == ()

    def test_reason_values_are_stable_strings(self) -> None:
        """Pin the wire-stable values — old audit_log rows must
        continue to deserialise.  If any of these change, run a data
        migration first."""
        assert PolicyReason.PROTECTED_BRANCH.value == "protected_branch"
        assert PolicyReason.REQUIRES_APPROVALS.value == "requires_approvals"
        assert PolicyReason.REQUIRED_STATUS_CHECKS.value == "required_status_checks"
        assert PolicyReason.ALLOWED_PUSHERS_RESTRICTED.value == "allowed_pushers_restricted"
        assert PolicyReason.FORCE_PUSH_DISALLOWED.value == "force_push_disallowed"
        assert PolicyReason.FORCE_PUSH_USER_RESTRICTED.value == "force_push_user_restricted"


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("run", range(3))
def test_evaluation_is_deterministic(run: int) -> None:  # noqa: ARG001 — parametrize-only
    """Same inputs produce byte-identical decisions.  Critical for
    the audit_log: two byte-identical inputs MUST produce two
    byte-identical decision rows."""
    protection = ForgeBranchProtection(
        protected=True,
        required_approvals=2,
        required_status_checks=["ci/build", "ci/test"],
        allowed_pushers=["user:bob", "team:core"],
        allows_force_push=True,
        force_push_allowed_users=["user:carol"],
    )
    decisions = [
        _evaluator().evaluate(
            protection=protection,
            intent=_intent(force_push=True),
            actor=_alice(),
        )
        for _ in range(5)
    ]
    first = decisions[0]
    for d in decisions[1:]:
        assert d == first



class TestRulesTheForgeDidNotShow:
    """Bitbucket shows a branch's restrictions only to a repository admin, and Council asks for no
    admin scope (ADR-213). Such a push is not blocked — the forge enforces its own rules when it
    arrives — and the decision says, in the forge's words, that nothing was judged."""

    _BLIND = (
        "Bitbucket did not show this connection the branch's restrictions (HTTP 403; reading them "
        "takes repository admin) — Bitbucket enforces them when the push arrives"
    )

    def test_an_unread_branch_is_allowed_and_says_why_nothing_was_judged(self) -> None:
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(protected=False, unreadable_because=self._BLIND),
            intent=_intent(), actor=_alice(),
        )

        assert (decision.allowed, decision.requires_confirmation, decision.blocks) == (True, (), ())
        assert decision.unreadable_because == self._BLIND

    def test_rules_read_in_part_are_judged_and_the_rest_is_named(self) -> None:
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(
                protected=True, required_approvals=2, unreadable_because=self._BLIND,
            ),
            intent=_intent(), actor=_alice(),
        )

        assert decision.requires_confirmation == (
            PolicyReason.PROTECTED_BRANCH, PolicyReason.REQUIRES_APPROVALS,
        )
        assert decision.unreadable_because == self._BLIND

    def test_rules_read_whole_leave_nothing_unread(self) -> None:
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(protected=True), intent=_intent(), actor=_alice(),
        )

        assert decision.unreadable_because == ""

    def test_the_sentence_is_no_reason_a_person_must_tick(self) -> None:
        """A checkbox would ask a person to vouch for rules nobody could read."""
        decision = _evaluator().evaluate(
            protection=ForgeBranchProtection(protected=False, unreadable_because=self._BLIND),
            intent=_intent(), actor=_alice(),
        )

        assert decision.reason_codes() == ()
