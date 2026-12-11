import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { StartCommits } from './StartCommits'
import type { CommitAtStart } from '@/types/api'

/**
 * Where a run started from (ADR-203). Measured 2026-10-12: neither the analysis page nor the
 * history named a commit, though the run knew every repository's head.
 */

const KEYCLOAK: CommitAtStart = {
  repo: 'keycloak',
  sha: '4f0c2a9e1b7d3c5a6e8f90123456789abcdef012',
  subject: 'Fix the Organizations domain lookup',
  committed_at: '2026-10-11T09:30:00+02:00',
}
const WEB: CommitAtStart = {
  repo: 'web',
  sha: 'b'.repeat(40),
  subject: 'Add the account console',
  committed_at: '2026-10-10T08:00:00+00:00',
}

describe('StartCommits on the analysis page', () => {
  it('names the short sha and the subject of a single repository', () => {
    render(<StartCommits commits={[KEYCLOAK]} running={false} />)
    expect(screen.getByText('4f0c2a9')).toBeInTheDocument()
    expect(screen.getByText('Fix the Organizations domain lookup')).toBeInTheDocument()
    // One repository: its name would only repeat the project.
    expect(screen.queryByText('keycloak')).not.toBeInTheDocument()
    expect(screen.getByText('4f0c2a9').closest('[title]')).toHaveAttribute(
      'title', expect.stringContaining(KEYCLOAK.sha),
    )
  })

  it('names every repository when there are several', () => {
    render(<StartCommits commits={[KEYCLOAK, WEB]} running={false} />)
    expect(screen.getByText('keycloak')).toBeInTheDocument()
    expect(screen.getByText('web')).toBeInTheDocument()
    expect(screen.getByText('bbbbbbb')).toBeInTheDocument()
  })

  it('says a finished run recorded no commit rather than showing nothing', () => {
    render(<StartCommits commits={null} running={false} />)
    expect(screen.getByText('Commit not recorded')).toBeInTheDocument()
  })

  it('says a running run has not recorded it yet', () => {
    render(<StartCommits commits={undefined} running />)
    expect(screen.getByText('Commit not recorded yet')).toBeInTheDocument()
  })
})

describe('StartCommits in a history row', () => {
  it('shows the first repository and counts the rest, with every one in the title', () => {
    render(<StartCommits commits={[KEYCLOAK, WEB]} running={false} compact />)
    expect(screen.getByText('4f0c2a9')).toBeInTheDocument()
    expect(screen.getByText('+1')).toBeInTheDocument()
    const cell = screen.getByText('4f0c2a9').closest('[title]')
    expect(cell).toHaveAttribute('title', expect.stringContaining('web'))
    expect(cell).toHaveAttribute('title', expect.stringContaining('Add the account console'))
  })

  it('a row without a recorded commit says so in a word', () => {
    render(<StartCommits commits={null} running={false} compact />)
    expect(screen.getByText('not recorded')).toBeInTheDocument()
  })
})
