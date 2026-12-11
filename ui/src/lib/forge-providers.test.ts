import { describe, expect, it } from 'vitest'
import { providerDisplayName } from './forge-providers'

describe('providerDisplayName', () => {
  it('names every forge of the registry by its maker’s name', () => {
    expect(providerDisplayName('gitlab')).toBe('GitLab')
    expect(providerDisplayName('github')).toBe('GitHub')
    expect(providerDisplayName('bitbucket')).toBe('Bitbucket')
  })

  it('reads a local project, or one with no provider, as Local', () => {
    expect(providerDisplayName('local')).toBe('Local')
    expect(providerDisplayName(null)).toBe('Local')
    expect(providerDisplayName(undefined)).toBe('Local')
  })

  it('shows a provider this UI does not know as it came', () => {
    expect(providerDisplayName('gitea')).toBe('gitea')
  })
})
