/**
 * Pure tests for ``shouldShowRateLimitBanner``.
 *
 * The bug that triggered this test file: bridge forwards
 * ``rate_limit_status`` envelopes on every turn carrying status fields
 * AND policy metadata.  When the user hits no limit at all but their
 * org has overage disabled, the bridge sends
 * ``{status: "allowed", overage_disabled_reason: "org_level_disabled", ...}``.
 *
 * The old condition ``status !== 'allowed' || overageDisabledReason``
 * surfaced this as a yellow "5-hour limit allowed · overage disabled"
 * banner, which trains users to ignore the banner — by the time a real
 * exceedance lands it looks like the same noise.
 *
 * The fixed predicate hides the banner unless the status itself signals
 * something actionable (warning / exceeded).
 */

import { describe, expect, it } from 'vitest'

import { shouldShowRateLimitBanner } from './rate-limit-banner'


describe('shouldShowRateLimitBanner', () => {
  it('returns false when status is null', () => {
    expect(shouldShowRateLimitBanner(null)).toBe(false)
  })

  it('returns false when status is "allowed" (healthy session)', () => {
    expect(shouldShowRateLimitBanner({
      status: 'allowed',
      rateLimitType: 'five_hour',
      resetsAt: 0,
      isUsingOverage: false,
      overageDisabledReason: '',
    })).toBe(false)
  })

  it('returns false when status is "allowed" even if overage is org-disabled (regression guard)', () => {
    // This was the bug: a healthy session with overage_disabled_reason
    // set to "org_level_disabled" used to render a misleading yellow
    // banner ("5-hour limit allowed · overage disabled ...").
    expect(shouldShowRateLimitBanner({
      status: 'allowed',
      rateLimitType: 'five_hour',
      resetsAt: 1234567890,
      isUsingOverage: false,
      overageDisabledReason: 'org_level_disabled',
    })).toBe(false)
  })

  it('returns true when status is "warning"', () => {
    expect(shouldShowRateLimitBanner({
      status: 'warning',
      rateLimitType: 'five_hour',
      resetsAt: 1234567890,
      isUsingOverage: false,
      overageDisabledReason: '',
    })).toBe(true)
  })

  it('returns true when status is "exceeded"', () => {
    expect(shouldShowRateLimitBanner({
      status: 'exceeded',
      rateLimitType: 'weekly',
      resetsAt: 1234567890,
      isUsingOverage: true,
      overageDisabledReason: '',
    })).toBe(true)
  })

  it('returns true when status is "exceeded" AND overage policy info is present', () => {
    // The overage info is still shown inside the banner via
    // ``overageNote`` — it's just no longer the trigger to show it.
    expect(shouldShowRateLimitBanner({
      status: 'exceeded',
      rateLimitType: 'five_hour',
      resetsAt: 1234567890,
      isUsingOverage: false,
      overageDisabledReason: 'org_level_disabled',
    })).toBe(true)
  })
})
