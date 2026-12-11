import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const mockPost = vi.fn()
const mockGet = vi.fn()

vi.mock('@/lib/api-client', () => ({
  apiClient: {
    post: (...args: unknown[]) => mockPost(...args),
    get: (...args: unknown[]) => mockGet(...args),
  },
}))

vi.mock('@/features/dashboard/api/use-projects', () => ({
  useProjects: () => ({
    data: { projects: [{ id: 'src', name: 'keycloak' }, { id: 'tgt', name: 'keycloak-bench' }] },
  }),
}))

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

import { CopyToProjectDialog } from './CopyToProjectDialog'

const RESULT = {
  imported_conventions: 1, imported_knowledge: 0, renamed_conventions: 0, renamed_knowledge: 0,
  placeholder_users_created: 0, missing_authors: 0, unchanged_conventions: 0, unchanged_knowledge: 0,
  adopted_conventions: 0, adopted_knowledge: 0, indexed_knowledge: 0, index_failures: 0,
  relinked_knowledge: 0, knowledge_links: 0, relinked_conventions: 1, convention_links: 12,
  link_failures: 0, knowledge_cited_links: 0, revisions_written: 0, revisions_not_replayed: 0,
  revisions_unplaced: 0, repositories_named: true, repository_renames: { keycloak: 'keycloak-bench' },
  unmapped_repositories: [], references_rewritten: 3, references_kept_both: 0, references_left_on_unmapped: 0,
}

function run(state: string) {
  return {
    run_id: 'run-1', state, kind: 'copy', phase: state === 'RUNNING' ? 'queued' : 'done',
    entries_done: state === 'RUNNING' ? 0 : 1, entries_total: 1,
    result: state === 'COMPLETED' ? RESULT : null,
    copy: state === 'COMPLETED' ? { copied: 0, updated: 0, overwritten: 1, skipped: 0, adopted: 0, unchanged: 0 } : null,
    failure_reason: '',
  }
}

function dialog(selectedFqns: string[], onCopied: () => void) {
  return (
    <CopyToProjectDialog
      open
      onOpenChange={vi.fn()}
      sourceProjectId="src"
      itemKind="conventions"
      selectedFqns={selectedFqns}
      onCopied={onCopied}
    />
  )
}

function renderDialog(onCopied = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } })
  const view = render(<QueryClientProvider client={client}>{dialog(['src::convention/a'], onCopied)}</QueryClientProvider>)
  /** The page as it is once `onCopied` has cleared its selection, with the dialog still open. */
  const clearSelection = () =>
    view.rerender(<QueryClientProvider client={client}>{dialog([], onCopied)}</QueryClientProvider>)
  return Object.assign(onCopied, { clearSelection })
}

beforeEach(() => {
  mockPost.mockReset()
  mockGet.mockReset()
})

describe('CopyToProjectDialog', () => {
  it('previews, copies, and follows the run to the end', async () => {
    mockPost.mockImplementation((url: string) => {
      if (url === '/projects/src/copy-selection/preview') {
        return Promise.resolve({
          data: {
            conflicts: [{ source_fqn: 'src::convention/a', kind: 'convention', source_label: 'A', target_fqn: 'tgt::convention/a', existing_label: 'A (theirs)' }],
            own_copy_source_fqns: [], clean_source_fqns: [], identical_source_fqns: [],
            repository_renames: { keycloak: 'keycloak-bench' }, unmapped_repositories: ['docs'],
          },
        })
      }
      return Promise.resolve({ data: run('RUNNING') })
    })
    mockGet.mockResolvedValue({ data: run('COMPLETED') })
    const onCopied = renderDialog()

    fireEvent.change(screen.getByLabelText('Target project'), { target: { value: 'tgt' } })
    fireEvent.click(screen.getByRole('button', { name: /Continue/ }))

    expect(await screen.findByText(/will be renamed from/)).toHaveTextContent(
      'References to code will be renamed from keycloak to keycloak-bench.',
    )
    expect(screen.getByText(/No repository in the target matches/)).toHaveTextContent('docs')
    fireEvent.click(screen.getByRole('button', { name: /^Copy$/ }))

    expect(await screen.findByText(/Copy finished/)).toBeInTheDocument()
    expect(mockPost).toHaveBeenCalledWith('/projects/src/copy-selection', {
      target_project_id: 'tgt',
      convention_fqns: ['src::convention/a'],
      knowledge_fqns: undefined,
      // Conflicts start checked: the person asked to copy, and unchecks what to skip.
      overwrite_source_fqns: ['src::convention/a'],
    })
    // The run is read back from the TARGET project, where the copy writes.
    expect(mockGet).toHaveBeenCalledWith('/projects/tgt/knowledge-import-runs/run-1')
    await waitFor(() => expect(onCopied).toHaveBeenCalledTimes(1))
  })

  it('keeps naming what it copied after the page clears its selection', async () => {
    mockPost.mockImplementation((url: string) =>
      Promise.resolve({
        data: url.endsWith('/preview')
          ? { conflicts: [], own_copy_source_fqns: [], clean_source_fqns: ['src::convention/a'], identical_source_fqns: [], repository_renames: {}, unmapped_repositories: [] }
          : run('RUNNING'),
      }),
    )
    mockGet.mockResolvedValue({ data: run('COMPLETED') })
    const onCopied = renderDialog()

    fireEvent.change(screen.getByLabelText('Target project'), { target: { value: 'tgt' } })
    fireEvent.click(screen.getByRole('button', { name: /Continue/ }))
    fireEvent.click(await screen.findByRole('button', { name: /^Copy$/ }))
    await waitFor(() => expect(onCopied).toHaveBeenCalledTimes(1))
    onCopied.clearSelection()

    // Measured live 2026-10-23: the finished dialog read "Copy 0 knowledge entries" over 400 copied.
    expect(screen.getByRole('heading', { name: /^Copy/ })).toHaveTextContent('Copy 1 conventions to another project')
    expect(screen.getByText(/Copy finished/)).toBeInTheDocument()
  })

  it('keeps the run in view while it is still going', async () => {
    mockPost.mockImplementation((url: string) =>
      Promise.resolve({
        data: url.endsWith('/preview')
          ? { conflicts: [], own_copy_source_fqns: [], clean_source_fqns: ['src::convention/a'], identical_source_fqns: [], repository_renames: {}, unmapped_repositories: [] }
          : run('RUNNING'),
      }),
    )
    mockGet.mockResolvedValue({ data: { ...run('RUNNING'), entries_total: 40, entries_done: 12 } })
    const onCopied = renderDialog()

    fireEvent.change(screen.getByLabelText('Target project'), { target: { value: 'tgt' } })
    fireEvent.click(screen.getByRole('button', { name: /Continue/ }))
    fireEvent.click(await screen.findByRole('button', { name: /^Copy$/ }))

    expect(await screen.findByText(/12/)).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('12 of 40 entries')
    // The footer's Close beside the dialog's own: closing does not stop the copy.
    expect(screen.getAllByRole('button', { name: 'Close' })).toHaveLength(2)
    expect(onCopied).not.toHaveBeenCalled()
  })
})
