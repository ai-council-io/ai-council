import { describe, expect, it } from 'vitest'

import { analysisAllowed, anyPurgeRunning, purgeRunning, purgeState } from './purge-state'

describe('purgeState', () => {
  it('reads a project with no purge as none, whatever the wire left out', () => {
    expect(purgeState({})).toBe('none')
    expect(purgeState({ purge: null })).toBe('none')
    expect(purgeState({ purge: undefined })).toBe('none')
  })

  it('names the kind while it runs', () => {
    expect(purgeState({ purge: purge('delete') })).toBe('deleting')
    expect(purgeState({ purge: purge('clear') })).toBe('clearing')
  })

  it('says it stopped when the server wrote why', () => {
    expect(purgeState({ purge: purge('delete', 'the graph purge ran out of time') })).toBe(
      'delete-stopped',
    )
    expect(purgeState({ purge: purge('clear', 'vector-service unreachable') })).toBe(
      'clear-stopped',
    )
  })

  it('does not read an empty error as a stop', () => {
    expect(purgeState({ purge: purge('delete', '') })).toBe('deleting')
  })
})

describe('purgeRunning', () => {
  it('is true only while work goes on', () => {
    expect(purgeRunning({ purge: purge('delete') })).toBe(true)
    expect(purgeRunning({ purge: purge('clear') })).toBe(true)
    expect(purgeRunning({ purge: purge('delete', 'stopped') })).toBe(false)
    expect(purgeRunning({})).toBe(false)
  })

  it('finds one running purge among many projects', () => {
    expect(anyPurgeRunning([{}, { purge: purge('clear') }])).toBe(true)
    expect(anyPurgeRunning([{}, { purge: purge('clear', 'stopped') }])).toBe(false)
    expect(anyPurgeRunning(undefined)).toBe(false)
  })
})

describe('analysisAllowed', () => {
  it('matches what the orchestrator refuses: any deletion, and a clear still running', () => {
    expect(analysisAllowed({})).toBe(true)
    expect(analysisAllowed({ purge: purge('clear', 'vector-service unreachable') })).toBe(true)
    expect(analysisAllowed({ purge: purge('clear') })).toBe(false)
    expect(analysisAllowed({ purge: purge('delete') })).toBe(false)
    expect(analysisAllowed({ purge: purge('delete', 'stopped') })).toBe(false)
  })
})

function purge(kind: 'delete' | 'clear', error: string | null = null) {
  return { kind, requested_at: '2026-09-28T12:00:00+00:00', requested_by: 'admin-1', error }
}
