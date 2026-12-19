import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import { AxiosError, AxiosHeaders } from 'axios'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { ReactNode } from 'react'
import type { KnowledgeItem, KnowledgeListResponse } from '@/types/api'

/**
 * The Knowledge page writes from the line it reads (BR-1.4): the branch chosen in its picker, the
 * default branch when none is. A person has no working tree, so the picker IS the writer's line —
 * the same rule graph-service applies to an agent, whose line is measured from its tree (BR-1.2).
 *
 * The mutation hooks are stand-ins that record the line they were handed; what the hooks put on
 * the wire is held by `use-knowledge.writer-line.test.tsx`.
 */

const A = 'p1::knowledge/note/a'

interface Mut {
  mutate: ReturnType<typeof vi.fn>
  mutateAsync: ReturnType<typeof vi.fn>
  isPending: boolean
}
const newMut = (): Mut => ({ mutate: vi.fn(), mutateAsync: vi.fn().mockResolvedValue({}), isPending: false })
type Write = 'create' | 'update' | 'delete' | 'restore' | 'approve'
const muts: Record<Write, Mut> = {
  create: newMut(), update: newMut(), delete: newMut(), restore: newMut(), approve: newMut(),
}
/** The line each write hook was handed on the latest render. */
const lines: Partial<Record<Write, { branch: string } | undefined>> = {}
/** The branch each listing read asked for. */
const reads: string[] = []

function entry(fqn: string, title: string): KnowledgeItem {
  return {
    fqn, type: 'note', title, format: 'markdown', tags: [], authors: [], linked_count: 0,
    created_at: null, updated_at: null, deleted_at: null,
  } as KnowledgeItem
}

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

vi.mock('../api/use-knowledge', () => {
  const hook = (name: Write) => (_p: string | undefined, line?: { branch: string }) => {
    lines[name] = line
    return muts[name]
  }
  return {
    useKnowledgePages: (_p: string | undefined, q: { branch?: string }) => {
      reads.push(q.branch ?? '')
      const entries = [entry(A, 'Alpha')]
      const first: KnowledgeListResponse = { entries, total: 1, base_total: 1, by_type: { note: 1 } }
      return {
        first, entries, isLoading: false, isRefreshing: false,
        hasMore: false, isLoadingMore: false, loadMore: vi.fn(),
      }
    },
    useKnowledgeDetail: (_p: string | undefined, fqn: string | null) => ({
      data: fqn ? { fqn, type: 'note', title: fqn, content: 'body', format: 'markdown', tags: [] } : undefined,
      isLoading: false,
      error: null,
    }),
    useMyDrafts: () => ({ data: { total: 2 } }),
    EVERY_BRANCH: '*',
    useCreateKnowledge: hook('create'),
    useUpdateKnowledge: hook('update'),
    useDeleteKnowledge: hook('delete'),
    useRestoreKnowledge: hook('restore'),
    useApproveKnowledge: hook('approve'),
    useRevalidateKnowledge: () => newMut(),
  }
})

vi.mock('@/lib/diagram/engine', () => ({ preloadDiagramEngine: vi.fn() }))
vi.mock('@/features/projects/api/use-project', () => ({ useProject: () => ({ data: { id: 'p1' } }) }))
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({ useCanOnProject: () => () => true }))

vi.mock('./KnowledgeCard', () => ({
  KnowledgeCard: (p: { entry: KnowledgeItem; onEdit: (f: string) => void }) => (
    <div data-testid={`card-${p.entry.title}`}>
      <button type="button" onClick={() => p.onEdit(p.entry.fqn)}>edit</button>
    </div>
  ),
}))

vi.mock('./DetailPanel', () => ({
  DetailPanel: (p: {
    editing: boolean; saveError: string | null; address?: string
    onSave: (fqn: string, data: { title: string }) => void
  }) => (
    <div data-testid="knowledge-detail" data-editing={p.editing}>
      <span data-testid="save-error">{p.saveError ?? ''}</span>
      <button type="button" onClick={() => p.onSave(p.address ?? '', { title: 'New title' })}>panel-save</button>
    </div>
  ),
}))

vi.mock('@/features/branches/components/BranchPicker', () => ({
  BranchPicker: (p: { value: string; onChange: (b: string) => void }) => (
    <select aria-label="branch" value={p.value} onChange={(e) => p.onChange(e.target.value)}>
      <option value="">Default branch</option>
      <option value="feat-b">feat-b</option>
    </select>
  ),
}))
vi.mock('./CreateKnowledgeDialog', () => ({ CreateKnowledgeDialog: () => null }))
vi.mock('./SeedPanel', () => ({ SeedPanel: () => null }))
vi.mock('./RequirementCoveragePanel', () => ({ RequirementCoveragePanel: () => null }))
vi.mock('@/features/telemetry/components/MostReadKnowledgePanel', () => ({
  MostReadKnowledgePanel: () => null,
}))
vi.mock('@/features/transfer/components/CopyToProjectDialog', () => ({ CopyToProjectDialog: () => null }))

const { KnowledgePage } = await import('./KnowledgePage')

function draw() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrap = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>
      <TooltipProvider>{children}</TooltipProvider>
    </QueryClientProvider>
  )
  return render(
    <MemoryRouter initialEntries={['/projects/p1/knowledge']}>
      <Routes>
        <Route path="/projects/:id/knowledge/:entryType?/:entryId?" element={<KnowledgePage />} />
      </Routes>
    </MemoryRouter>,
    { wrapper: wrap },
  )
}

const pick = (branch: string) => fireEvent.change(screen.getByLabelText('branch'), { target: { value: branch } })
const WRITES: Write[] = ['create', 'update', 'delete', 'restore', 'approve']
const lineOf = (w: Write) => lines[w]?.branch

beforeEach(() => {
  for (const w of WRITES) {
    muts[w] = newMut()
    lines[w] = undefined
  }
  reads.length = 0
})

describe('KnowledgePage — a write goes out from the branch the page reads (BR-1.4)', () => {
  it('every write is handed the default view while no branch is picked', () => {
    draw()
    for (const w of WRITES) expect(lineOf(w), w).toBe('')
  })

  it('every write follows the picker to the branch the person chose', () => {
    draw()
    pick('feat-b')
    expect(reads.at(-1)).toBe('feat-b')
    for (const w of WRITES) expect(lineOf(w), w).toBe('feat-b')
  })

  it('"my drafts" reads every branch, but a write still comes from one line — never "*"', () => {
    draw()
    pick('feat-b')
    fireEvent.click(screen.getByRole('button', { name: 'Show my drafts (2)' }))
    expect(reads.at(-1)).toBe('*')
    for (const w of WRITES) expect(lineOf(w), w).toBe('feat-b')
  })

  it('a save refused for its line shows the server\'s sentence and keeps the editor open', () => {
    const sentence =
      "Knowledge entry p1::knowledge/note/a lives on branch 'feat-a', which a writer on branch 'feat-b' does not see"
    const refusal = new AxiosError('Request failed with status code 409', 'ERR_BAD_REQUEST', undefined, undefined, {
      status: 409, statusText: 'Conflict', headers: {}, config: { headers: new AxiosHeaders() },
      data: { detail: { error: 'failed_precondition', message: sentence } },
    })
    muts.update.mutate.mockImplementation((_v: unknown, cb?: { onError?: (e: unknown) => void }) => cb?.onError?.(refusal))
    draw()
    pick('feat-b')
    fireEvent.click(within(screen.getByTestId('card-Alpha')).getByText('edit'))
    fireEvent.click(screen.getByText('panel-save'))
    expect(screen.getByTestId('save-error')).toHaveTextContent(sentence)
    expect(screen.getByTestId('knowledge-detail')).toHaveAttribute('data-editing', 'true')
  })
})
