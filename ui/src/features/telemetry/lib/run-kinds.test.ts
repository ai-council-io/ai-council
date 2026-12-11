import { describe, expect, it } from 'vitest'
import {
  ALL_RUNS,
  RUN_GROUPS,
  groupCalls,
  runGroup,
  unattributedCause,
  visibleGroups,
} from './run-kinds'

const COUNTS = [
  { run_kind: 'job', calls: 23_110 },
  { run_kind: 'interactive', calls: 900 },
  { run_kind: 'chat', calls: 40 },
  { run_kind: 'smoke', calls: 323 },
  { run_kind: 'not_recorded', calls: 15_000 },
]

describe('run groups', () => {
  it('counts a group as the sum of its kinds, and All as everything', () => {
    expect(groupCalls(COUNTS, runGroup('people'))).toBe(940)
    expect(groupCalls(COUNTS, runGroup('jobs'))).toBe(23_110)
    expect(groupCalls(COUNTS, ALL_RUNS)).toBe(39_373)
  })

  it('never counts a row nobody labelled as a person', () => {
    // `not_recorded` is a group of its own; folding it into "With people" would put every call
    // written before migration 024 among the people the filter exists to separate.
    expect(runGroup('people').kinds).not.toContain('not_recorded')
    expect(groupCalls(COUNTS, runGroup('not_recorded'))).toBe(15_000)
  })

  it('shows the unrecognised group only while there is something in it, or it is selected', () => {
    expect(visibleGroups(COUNTS, 'all').map((g) => g.key)).not.toContain('unknown')
    expect(visibleGroups([...COUNTS, { run_kind: 'unknown', calls: 2 }], 'all').map((g) => g.key))
      .toContain('unknown')
    // The selected chip stays at zero: hiding it would leave an empty panel and no way back.
    expect(visibleGroups(COUNTS, 'unknown').map((g) => g.key)).toContain('unknown')
  })

  it('keeps every fixed group whatever the counts say', () => {
    const fixed = RUN_GROUPS.filter((g) => !g.onlyWhenPresent).map((g) => g.key)
    expect(visibleGroups([], 'all').map((g) => g.key)).toEqual(fixed)
  })

  it('falls back to All for a key it does not know', () => {
    expect(runGroup('nonsense')).toBe(ALL_RUNS)
  })
})

describe('why a call names no session', () => {
  const cause = (session_source: string, run_kind: string) =>
    unattributedCause({ session_source, run_kind, calls: 1 })

  it('sends a bridge without its marker to the SessionStart hooks, not to install a bridge', () => {
    const text = cause('none', 'interactive')
    expect(text).toMatch(/SessionStart marker/)
    expect(text).toMatch(/install-hooks\.sh/)
  })

  it('tells a launcher that named no run apart from a person without a bridge', () => {
    // The same `absent`, two different repairs: one a person can apply, one they cannot.
    expect(cause('absent', 'job')).toMatch(/launcher named no session/)
    expect(cause('absent', 'job')).toMatch(/nothing to install/)
    expect(cause('absent', 'not_recorded')).toMatch(/no session bridge/)
    expect(cause('absent', 'not_recorded')).toMatch(/start a new session/)
  })

  it('says an HTTP registration cannot name an interactive session', () => {
    expect(cause('absent', 'interactive')).toMatch(/AI_COUNCIL_MCP_TRANSPORT=http/)
  })

  it('asks for nothing on rows written before the cause was recorded', () => {
    expect(cause('not_recorded', 'not_recorded')).toMatch(/Nothing to repair/)
  })

  it('names a source it has no words for instead of inventing a repair', () => {
    expect(cause('spawner', 'job')).toMatch(/"spawner"/)
    expect(cause('spawner', 'job')).toMatch(/should not happen/)
  })
})
