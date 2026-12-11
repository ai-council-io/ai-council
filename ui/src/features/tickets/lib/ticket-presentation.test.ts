import { describe, expect, it } from 'vitest'
import { pollTone } from './ticket-presentation'

// A binding's poll verdict names the credential with its tracker's own word: GitHub's is a
// token, Redmine's a key. "No API key" on a GitHub binding sent the reader looking for a
// key GitHub does not have (2026-09-28).
describe('pollTone', () => {
  it.each([
    ['github', 'NO_CREDENTIAL', 'No token'],
    ['github', 'UNAUTHORIZED', 'Token rejected'],
    ['redmine', 'NO_CREDENTIAL', 'No key'],
    ['redmine', 'UNAUTHORIZED', 'Key rejected'],
    ['jira', 'NO_CREDENTIAL', 'No token'],
    ['jira', 'UNAUTHORIZED', 'Token rejected'],
  ])('%s %s reads "%s"', (provider, status, label) => {
    expect(pollTone(status, provider).label).toBe(label)
  })

  it('a tracker this build does not know gets the neutral word, not another tracker’s', () => {
    // YouTrack: a real tracker Council does not read.
    expect(pollTone('NO_CREDENTIAL', 'youtrack').label).toBe('No credentials')
    expect(pollTone('UNAUTHORIZED', 'youtrack').label).toBe('Credentials rejected')
  })

  it('the other verdicts do not depend on the tracker', () => {
    expect(pollTone('OK', 'github').label).toBe('Synced')
    expect(pollTone('', 'github').label).toBe('Not polled yet')
  })
})
