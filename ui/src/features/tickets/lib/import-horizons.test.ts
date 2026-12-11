import { describe, expect, it } from 'vitest'
import { defaultHorizon, describeHorizon, formatCount, horizonStart } from './import-horizons'

const at = (iso: string) => Date.parse(iso) / 1000

describe('horizonStart', () => {
  it('is midnight UTC on the same day N calendar months back', () => {
    expect(horizonStart(3, new Date('2026-09-28T14:05:00Z'))).toBe(at('2026-06-28T00:00:00Z'))
  })

  it('lands on the last day of a shorter month instead of rolling into the next', () => {
    // 31 March minus one month: February has no 31st, and JS would otherwise answer 3 March.
    expect(horizonStart(1, new Date('2026-03-31T10:00:00Z'))).toBe(at('2026-02-28T00:00:00Z'))
  })

  it('crosses a year boundary', () => {
    expect(horizonStart(12, new Date('2026-01-15T00:00:00Z'))).toBe(at('2025-01-15T00:00:00Z'))
  })

  it('is null for the whole history', () => {
    expect(horizonStart(null, new Date('2026-09-28T00:00:00Z'))).toBeNull()
  })
})

describe('defaultHorizon', () => {
  it('offers the whole history when the tracker says it is small', () => {
    expect(defaultHorizon({ m1: 3, m3: 9, m6: 20, m12: 40, all: 116 })).toBe('all')
  })

  it('offers the widest horizon within the budget on a large tracker', () => {
    // keycloak/keycloak, 2026-09-28: 1 178 issues updated in the last month, 20 545 in all.
    expect(defaultHorizon({ m1: 120, m3: 400, m6: 900, m12: 3000, all: 20545 })).toBe('m3')
  })

  it('never takes an unknown count for a small one', () => {
    expect(defaultHorizon({ m1: 50, m3: null, m6: null, m12: null, all: null })).toBe('m1')
  })

  it('falls back to the narrowest when even that is over the budget', () => {
    expect(defaultHorizon({ m1: 1178, m3: 2523, all: 20545 })).toBe('m1')
  })
})

describe('describeHorizon', () => {
  it('reads an unset horizon as the whole history', () => {
    expect(describeHorizon(null)).toBe('the whole history')
    expect(describeHorizon(0)).toBe('the whole history')
  })

  it('reads a set one as a date', () => {
    expect(describeHorizon(at('2026-06-28T00:00:00Z'))).toMatch(/^since .*2026/)
  })
})

describe('formatCount', () => {
  it('shows an unknown count as a dash, never as zero', () => {
    expect(formatCount(null)).toBe('—')
    expect(formatCount(0)).toBe('0')
  })
})
