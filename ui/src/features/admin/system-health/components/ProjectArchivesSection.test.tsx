import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import type { ProjectArchive } from '../api/use-project-archives'

let listing: { data?: { archives: ProjectArchive[] }; isLoading: boolean; isError: boolean }
const downloadMutate = vi.fn()

vi.mock('../api/use-project-archives', () => ({
  useProjectArchives: () => listing,
  useDownloadProjectArchive: () => ({ mutate: downloadMutate, isPending: false, variables: undefined }),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

import { ProjectArchivesSection } from './ProjectArchivesSection'

function archive(over: Partial<ProjectArchive> = {}): ProjectArchive {
  return {
    id: 'arch-1',
    project_id: '0a8f1c52-6b1e-4d0f-9d5e-3f9a1b2c4d5e',
    project_name: 'keycloak (old)',
    company_id: 'co-1',
    archived_by: 'admin-1',
    reason: 'delete',
    archived_at: '2026-09-27T18:30:00+00:00',
    knowledge_entries: 14,
    conventions: 29,
    bundle_bytes: 48_213,
    ...over,
  }
}

beforeEach(() => {
  listing = { data: { archives: [] }, isLoading: false, isError: false }
  downloadMutate.mockReset()
})

describe('ProjectArchivesSection (ADR-180)', () => {
  it('lists each deleted project with what its archive holds', () => {
    listing = { data: { archives: [archive()] }, isLoading: false, isError: false }
    render(<ProjectArchivesSection />)
    const row = screen.getByTestId('archive-row')
    expect(row).toHaveTextContent('keycloak (old)')
    expect(row).toHaveTextContent('14')
    expect(row).toHaveTextContent('29')
  })

  it('counts in words that agree with the number', () => {
    listing = {
      data: { archives: [archive({ knowledge_entries: 1, conventions: 1 })] },
      isLoading: false,
      isError: false,
    }
    render(<ProjectArchivesSection />)
    const row = screen.getByTestId('archive-row')
    expect(row).toHaveTextContent('1 knowledge entry')
    expect(row).not.toHaveTextContent('1 knowledge entries')
    expect(row).toHaveTextContent('1 convention')
  })

  it('downloads the bundle', () => {
    listing = { data: { archives: [archive()] }, isLoading: false, isError: false }
    render(<ProjectArchivesSection />)
    fireEvent.click(screen.getByRole('button', { name: /download/i }))
    expect(downloadMutate).toHaveBeenCalledWith('arch-1', expect.anything())
  })

  it('says an empty list does not cover deletions from before archives existed', () => {
    render(<ProjectArchivesSection />)
    expect(screen.getByTestId('archives-empty')).toHaveTextContent(/before/i)
  })

  it('says it could not read the list rather than showing an empty one', () => {
    listing = { data: undefined, isLoading: false, isError: true }
    render(<ProjectArchivesSection />)
    expect(screen.getByText(/could not be read/i)).toBeInTheDocument()
    expect(screen.queryByTestId('archives-empty')).toBeNull()
  })

  it('marks an archive taken from data left behind apart from one taken at a deletion', () => {
    listing = {
      data: { archives: [archive({ reason: 'orphan', project_name: '' })] },
      isLoading: false,
      isError: false,
    }
    render(<ProjectArchivesSection />)
    expect(screen.getByTestId('archive-row')).toHaveTextContent(/left behind/i)
  })
})
