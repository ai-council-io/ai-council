import { describe, expect, it } from 'vitest'

import type { RateLimitStatus } from '../api/use-claude-ws'
import { formatReset, limitHeadline, limitWindowLabel } from '../lib/rate-limit-banner'


/**
 * The banner's WORDS.
 *
 * A user reported this banner in May 2026 reading "5-hour limit allowed ·
 * overage disabled (org_level_disabled)". That round fixed WHEN it shows and
 * left WHAT it says. The vendor then began sending `seven_day` and
 * `allowed_warning`, and the same ugliness came back through the other door —
 * seen live on 2026-08-27 as "seven_day limit allowed_warning · resets in
 * 115h 10m".
 *
 * So these tests are about vocabulary, and the cases that matter are the ones
 * nobody has enumerated yet.
 */
describe('limitWindowLabel — derived, so an unknown window still reads as English', () => {
  it.each([
    ['five_hour', 'five-hour'],
    ['seven_day', 'seven-day'],
    ['weekly', 'weekly'],
  ])('%s reads as "%s"', (wire, shown) => {
    expect(limitWindowLabel(wire)).toBe(shown)
  })

  it('handles a window the vendor has not invented yet', () => {
    // THE regression bar. `seven_day` was exactly this case in August and the
    // two-entry map printed it raw.
    expect(limitWindowLabel('thirty_day')).toBe('thirty-day')
  })

  it('says something rather than nothing when the field is empty', () => {
    expect(limitWindowLabel('')).toBe('usage')
    expect(limitWindowLabel('   ')).toBe('usage')
  })
})

describe('limitHeadline — never the wire value', () => {
  const status = (over: Partial<RateLimitStatus>): RateLimitStatus => ({
    status: 'warning', rateLimitType: 'five_hour', resetsAt: 0,
    isUsingOverage: false, overageDisabledReason: '', ...over,
  })

  it('does not put the word "allowed" in a warning banner', () => {
    const line = limitHeadline(status({ status: 'allowed_warning', rateLimitType: 'seven_day' }))

    expect(line).toBe('You are close to your seven-day usage limit')
    expect(line).not.toContain('allowed')
    expect(line).not.toContain('_')
  })

  it('says the allowance is gone when it is', () => {
    expect(limitHeadline(status({ status: 'exceeded' })))
      .toBe('Your five-hour usage limit is used up')
  })

  it('never leaks an unknown status into the sentence', () => {
    const line = limitHeadline(status({ status: 'some_new_vendor_state' }))

    expect(line).not.toContain('some_new_vendor_state')
    expect(line).toContain('close to your')
  })
})

describe('formatReset — a horizon, not an arithmetic problem', () => {
  const inHours = (h: number) => Math.floor(Date.now() / 1000) + h * 3600

  it('gives days once the minutes stop mattering', () => {
    // Live value that prompted this: "in 115h 10m".
    expect(formatReset(inHours(115))).toBe('in 5 days')
  })

  it('keeps hours and minutes while they are actionable', () => {
    expect(formatReset(inHours(3))).toMatch(/^in 2h 59m$|^in 3h$/)
  })

  it('says soon rather than a negative number for a stale reading', () => {
    expect(formatReset(inHours(-1))).toBe('soon')
  })

  it('does not invent a time it was never told', () => {
    expect(formatReset(0)).toBe('at an unknown time')
  })
})
