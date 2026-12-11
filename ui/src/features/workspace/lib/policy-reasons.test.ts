import { describe, expect, it } from 'vitest'
import {
  KNOWN_POLICY_REASON_CODES,
  describePolicyReason,
} from './policy-reasons'

// PolicyReason translation table tests (T8.3.5.b.1).
//
// Pin every documented code → ensures the UI is in sync with the
// backend's PolicyReason StrEnum (T8.3.4.a).  Adding a code on the
// backend without updating the UI table would render the fallback
// row — visible regression that this suite would catch.

describe('describePolicyReason', () => {
  it('describes protected_branch with a non-hard-block label', () => {
    const info = describePolicyReason('protected_branch')
    expect(info.label).toMatch(/protected branch/i)
    expect(info.isHardBlock).toBe(false)
  })

  it('describes requires_approvals as confirm-able', () => {
    const info = describePolicyReason('requires_approvals')
    expect(info.label).toMatch(/approvals/i)
    expect(info.isHardBlock).toBe(false)
  })

  it('describes required_status_checks as confirm-able', () => {
    const info = describePolicyReason('required_status_checks')
    expect(info.label).toMatch(/status checks/i)
    expect(info.isHardBlock).toBe(false)
  })

  it('describes allowed_pushers_restricted as confirm-able', () => {
    const info = describePolicyReason('allowed_pushers_restricted')
    expect(info.label).toMatch(/push permission/i)
    expect(info.isHardBlock).toBe(false)
  })

  it('describes force_push_disallowed as a hard block', () => {
    const info = describePolicyReason('force_push_disallowed')
    expect(info.label).toMatch(/force-push/i)
    expect(info.isHardBlock).toBe(true)
  })

  it('describes force_push_user_restricted as a hard block', () => {
    const info = describePolicyReason('force_push_user_restricted')
    expect(info.label).toMatch(/force-push/i)
    expect(info.isHardBlock).toBe(true)
  })

  it('falls back gracefully for an unknown code (forward compat)', () => {
    // Future backend extension — the UI must NOT crash before the FE
    // is redeployed; instead surface the raw code so ops can grep.
    const info = describePolicyReason('time_window_restricted')
    expect(info.label).toMatch(/unrecognised/i)
    expect(info.label).toContain('time_window_restricted')
    // Defaults to non-hard-block so the operator can still attempt
    // confirmation if the api-gateway classified the violation as
    // confirmations_missing.
    expect(info.isHardBlock).toBe(false)
  })

  it('every documented code is described and ordered consistently', () => {
    // Pin the full vocabulary so a future PolicyReasonCode union
    // change has to update the table at the same time as the type.
    expect(KNOWN_POLICY_REASON_CODES).toEqual([
      'protected_branch',
      'requires_approvals',
      'required_status_checks',
      'allowed_pushers_restricted',
      'force_push_disallowed',
      'force_push_user_restricted',
    ])
    for (const code of KNOWN_POLICY_REASON_CODES) {
      const info = describePolicyReason(code)
      // Non-empty label + explanation prove the table covers every
      // listed code (no half-typed entry).
      expect(info.label.length).toBeGreaterThan(0)
      expect(info.explanation.length).toBeGreaterThan(0)
    }
  })
})
