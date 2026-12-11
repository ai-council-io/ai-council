import { describe, it, expect } from 'vitest'
import type { ProjectRepository } from '@/types/api'

import { describeRepositories } from './project-summary'

function repo(name: string, provider: ProjectRepository['provider']): ProjectRepository {
  return {
    id: `r-${name}`,
    project_id: 'p-1',
    name,
    description: '',
    provider,
    canonical_url: `https://example.test/${name}.git`,
  }
}

describe('describeRepositories', () => {
  it('returns null for a legacy response that carries no repositories field', () => {
    // Distinct from `[]`: the gateway did not say, so the caller must render nothing
    // rather than claim the project has no code.
    expect(describeRepositories(undefined)).toBeNull()
  })

  it('names the knowledge-only case instead of saying "0 repositories"', () => {
    expect(describeRepositories([])).toBe('No code — knowledge & chat only')
  })

  it('uses the singular for one repository and names its provider', () => {
    expect(describeRepositories([repo('api', 'gitlab')])).toBe('1 repository · gitlab')
  })

  it('uses the plural and joins the distinct providers', () => {
    expect(describeRepositories([repo('api', 'gitlab'), repo('web', 'local')])).toBe(
      '2 repositories · gitlab + local',
    )
  })

  it('collapses duplicate providers so two gitlab repos read as one provider', () => {
    expect(describeRepositories([repo('api', 'gitlab'), repo('web', 'gitlab')])).toBe(
      '2 repositories · gitlab',
    )
  })

  it('falls back to "local" when a row carries no provider', () => {
    // The type forbids it; rows written before the forge identity migration do not.
    const legacy = { ...repo('api', 'gitlab'), provider: '' as ProjectRepository['provider'] }
    expect(describeRepositories([legacy])).toBe('1 repository · local')
  })
})
