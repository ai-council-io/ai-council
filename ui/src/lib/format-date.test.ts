import { describe, expect, it } from 'vitest'
import { formatDuration } from './format-date'

const at = (seconds: number) => new Date(Date.UTC(2026, 8, 30, 15, 0, 0) + seconds * 1000).toISOString()

describe('formatDuration', () => {
  it('says nothing for a run that never started', () => {
    expect(formatDuration(null, null)).toBe('-')
  })

  it('counts seconds, then minutes and seconds', () => {
    expect(formatDuration(at(0), at(0.4))).toBe('<1s')
    expect(formatDuration(at(0), at(45))).toBe('45s')
    expect(formatDuration(at(0), at(192))).toBe('3m 12s')
    expect(formatDuration(at(0), at(59 * 60 + 59))).toBe('59m 59s')
  })

  it('counts hours and minutes past the hour — a large analysis runs longer than one', () => {
    // keycloak's first run took 49 minutes, the review of a large branch several hours.
    expect(formatDuration(at(0), at(60 * 60))).toBe('1h 0m')
    expect(formatDuration(at(0), at(75 * 60 + 3))).toBe('1h 15m')
    expect(formatDuration(at(0), at(26 * 3600))).toBe('26h 0m')
  })

  it('does not show a negative span when the reader clock trails the server', () => {
    expect(formatDuration(at(10), at(0))).toBe('<1s')
  })
})
