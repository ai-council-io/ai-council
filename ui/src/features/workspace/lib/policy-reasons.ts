// PolicyReason → human-label translation table for the workspace
// push UI (T8.3.5.b.1, knowledge entry «T8.3.5.a Push endpoint
// wire-format parser»).
//
// The codes are wire-stable (PolicyReason StrEnum values from
// services/rag-service/src/rag_service/push_policy.py).  This table
// is the single UI translation surface — labels render in:
//
//   * The BLOCK card when ``policy_blocked``: each reason listed as
//     a row with label + explanation + "cannot be confirmed away".
//   * The confirmation modal when ``confirmations_missing``: each
//     reason as a checkbox row with label + explanation; the
//     operator ticks → re-POST adds the code to confirmed_reasons.
//
// When the backend adds a new code (e.g. a future
// ``time_window_restricted``), label it here too.  The fallback
// branch in :func:`describePolicyReason` keeps unknown codes
// surfaced as a generic message rather than vanishing — old UI
// builds keep rendering against newer backends.

import type { PolicyReasonCode } from '@/types/api'

export interface PolicyReasonInfo {
  /** Short human label for badge / checkbox row title. */
  label: string
  /** Contextual one-liner explaining what the rule means. */
  explanation: string
  /**
   * True when this reason is a hard block forge-side regardless of
   * operator confirmation (force-push disallowed, etc).  UI shows it
   * in the disabled BLOCK card.  False reasons are confirm-able via
   * the checkbox modal.
   *
   * Only used for rendering decisions — the api-gateway response
   * already decides ``policy_blocked`` vs ``confirmations_missing``
   * based on the reason set as a whole.  This flag lets a future
   * UI variant render the same code in different sections (e.g. a
   * "force_push_disallowed" tag in the inline diff next to the
   * Push button).
   */
  isHardBlock: boolean
}

const KNOWN_POLICY_REASONS: Record<PolicyReasonCode, PolicyReasonInfo> = {
  protected_branch: {
    label: 'This is a protected branch',
    explanation:
      'The branch has protection rules configured on the forge — pushes need the operator to acknowledge they understand the implications.',
    isHardBlock: false,
  },
  requires_approvals: {
    label: 'Requires approvals before merge',
    explanation:
      'The branch protection requires reviewer approvals before a merge can land.  The push itself can proceed, but the operator should be aware merge will need reviewers.',
    isHardBlock: false,
  },
  required_status_checks: {
    label: 'Required status checks must pass',
    explanation:
      'The branch protection requires CI status checks to pass before merge.  The push itself can proceed; the merge gate enforces them later.',
    isHardBlock: false,
  },
  allowed_pushers_restricted: {
    label: 'Push permission is restricted',
    explanation:
      'The branch limits who can push.  We could not prove the operator is in the allow-list (we may not have the operator’s forge identity yet) — the forge will enforce on push regardless.',
    isHardBlock: false,
  },
  force_push_disallowed: {
    label: 'Force-push is disabled',
    explanation:
      'The branch protection forbids force-push.  This rule cannot be confirmed away — the operator must abandon the force-push or pick a different branch.',
    isHardBlock: true,
  },
  force_push_user_restricted: {
    label: 'Force-push is restricted to specific users',
    explanation:
      'The branch allows force-push but only for a specific list of users.  The operator’s forge identity is not in that list (or could not be resolved) — the forge will reject the push.',
    isHardBlock: true,
  },
}


/**
 * Resolve a policy reason code to a human-renderable description.
 *
 * Unknown codes (a backend addition the UI hasn't been redeployed
 * for) fall through to a generic label so the row still renders
 * with the raw code as a hint.  Marked as a non-hard-block by
 * default so the operator can attempt confirmation; the api-gateway
 * already classified the violation as policy_blocked vs
 * confirmations_missing based on the full reason set, so this is
 * cosmetic for unknown codes.
 */
export function describePolicyReason(code: string): PolicyReasonInfo {
  const known = (KNOWN_POLICY_REASONS as Record<string, PolicyReasonInfo>)[code]
  if (known) return known
  return {
    label: `Unrecognised policy reason (${code})`,
    explanation:
      'The backend reported a policy reason this UI build does not yet describe.  Refer to the raw error message for context.',
    isHardBlock: false,
  }
}


/**
 * The set of code strings the UI knows about — useful for tests and
 * for discriminated rendering when a caller wants to filter unknowns
 * out of a list rather than show the fallback row.
 */
export const KNOWN_POLICY_REASON_CODES: readonly PolicyReasonCode[] = [
  'protected_branch',
  'requires_approvals',
  'required_status_checks',
  'allowed_pushers_restricted',
  'force_push_disallowed',
  'force_push_user_restricted',
]
