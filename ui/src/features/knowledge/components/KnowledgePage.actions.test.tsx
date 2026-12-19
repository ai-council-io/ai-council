import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { toast } from 'sonner'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { ReactNode } from 'react'
import type { KnowledgeItem, KnowledgeListResponse } from '@/types/api'

/**
 * What the page does with an entry once a person acts on it: delete (with its confirmation), edit
 * and save, restore, approve, create, the diagram check, and the copy-to-project selection.
 *
 * The card, the detail panel and the two dialogs are stand-ins that expose the page's props as
 * buttons: what is pinned here is the page's wiring — which mutation runs, what it is told, what
 * the person is told, and where the address goes — not those components' own drawing, which their
 * own tests hold.
 */

const A = 'p1::knowledge/note/a'
const B = 'p1::knowledge/note/b'
const BASE = '/projects/p1/knowledge'

interface Mut {
  mutate: ReturnType<typeof vi.fn>
  mutateAsync: ReturnType<typeof vi.fn>
  isPending: boolean
}

const newMut = (): Mut => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false })

const muts = {
  create: newMut(), delete: newMut(), update: newMut(),
  restore: newMut(), revalidate: newMut(), approve: newMut(),
}

const world: {
  entries: KnowledgeItem[]; total?: number; hasMore: boolean; byType?: Record<string, number>
} = {
  entries: [], hasMore: false,
}

function item(fqn: string, title: string, extra: Partial<KnowledgeItem> = {}): KnowledgeItem {
  return {
    fqn, type: 'note', title, format: 'markdown', tags: [], authors: [], linked_count: 0,
    created_at: null, updated_at: null, deleted_at: null, ...extra,
  } as KnowledgeItem
}

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

vi.mock('../api/use-knowledge', () => ({
  useKnowledgePages: () => {
    const entries = world.entries
    const total = world.total ?? entries.length
    const first: KnowledgeListResponse = {
      entries, total, base_total: total, by_type: world.byType ?? { note: entries.length },
    }
    return {
      first, entries, isLoading: false, isRefreshing: false,
      hasMore: world.hasMore, isLoadingMore: false, loadMore: vi.fn(),
    }
  },
  useKnowledgeDetail: (_p: string | undefined, fqn: string | null) => ({
    data: fqn ? { fqn, type: 'note', title: fqn, content: 'body', format: 'markdown', tags: [] } : undefined,
    isLoading: false,
    error: null,
  }),
  useMyDrafts: () => ({ data: undefined }),
  EVERY_BRANCH: '*',
  useCreateKnowledge: () => muts.create,
  useDeleteKnowledge: () => muts.delete,
  useUpdateKnowledge: () => muts.update,
  useRestoreKnowledge: () => muts.restore,
  useRevalidateKnowledge: () => muts.revalidate,
  useApproveKnowledge: () => muts.approve,
}))

const preload = vi.fn()
vi.mock('@/lib/diagram/engine', () => ({ preloadDiagramEngine: (tone: string) => preload(tone) }))

vi.mock('./KnowledgeCard', () => ({
  KnowledgeCard: (p: {
    entry: KnowledgeItem; selected: boolean; selectable: boolean; checked: boolean
    onSelect: (f: string) => void; onDelete: (f: string) => void; onEdit: (f: string) => void
    onRestore: (f: string) => void; onApprove: (f: string) => void; onToggleCheck: (f: string) => void
  }) => (
    <div data-testid={`card-${p.entry.title}`} data-selected={p.selected} data-selectable={p.selectable} data-checked={p.checked}>
      <button type="button" onClick={() => p.onSelect(p.entry.fqn)}>open</button>
      <button type="button" onClick={() => p.onEdit(p.entry.fqn)}>edit</button>
      <button type="button" onClick={() => p.onDelete(p.entry.fqn)}>delete</button>
      <button type="button" onClick={() => p.onRestore(p.entry.fqn)}>restore</button>
      <button type="button" onClick={() => p.onApprove(p.entry.fqn)}>approve</button>
      <button type="button" onClick={() => p.onToggleCheck(p.entry.fqn)}>check</button>
    </div>
  ),
}))

vi.mock('./DetailPanel', () => ({
  DetailPanel: (p: {
    editing: boolean; saveError: string | null; isDeleted: boolean; pendingTitle?: string
    address?: string; isSaving: boolean
    onClose: () => void; onStartEdit: () => void; onCancelEdit: () => void
    onSave: (fqn: string, data: { title: string }) => void
    onDelete: () => void; onRestore: () => void
  }) => (
    <div
      data-testid="knowledge-detail"
      data-editing={p.editing}
      data-deleted={p.isDeleted}
      data-pending-title={p.pendingTitle ?? ''}
      data-address={p.address ?? ''}
      data-saving={p.isSaving}
    >
      <span data-testid="save-error">{p.saveError ?? ''}</span>
      <button type="button" onClick={p.onClose}>panel-close</button>
      <button type="button" onClick={p.onStartEdit}>panel-edit</button>
      <button type="button" onClick={p.onCancelEdit}>panel-cancel</button>
      <button type="button" onClick={() => p.onSave(p.address ?? '', { title: 'New title' })}>panel-save</button>
      <button type="button" onClick={p.onDelete}>panel-delete</button>
      <button type="button" onClick={p.onRestore}>panel-restore</button>
    </div>
  ),
}))

let createResult: unknown = null
vi.mock('./CreateKnowledgeDialog', () => ({
  CreateKnowledgeDialog: ({ onSubmit }: { onSubmit: (v: unknown) => Promise<unknown> }) => (
    <button
      type="button"
      onClick={async () => {
        createResult = await onSubmit({ title: 't', type: 'note', content: 'c' })
      }}
    >
      create-stub
    </button>
  ),
}))

vi.mock('@/features/transfer/components/CopyToProjectDialog', () => ({
  CopyToProjectDialog: (p: { open: boolean; selectedFqns: string[]; onCopied: () => void }) =>
    p.open ? (
      <div data-testid="copy-dialog">
        <span data-testid="copy-fqns">{p.selectedFqns.join(',')}</span>
        <button type="button" onClick={p.onCopied}>copied</button>
      </div>
    ) : null,
}))
vi.mock('@/features/branches/components/BranchPicker', () => ({ BranchPicker: () => null }))
vi.mock('@/features/projects/api/use-project', () => ({ useProject: () => ({ data: { id: 'p1' } }) }))
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({ useCanOnProject: () => () => true }))
vi.mock('./SeedPanel', () => ({ SeedPanel: () => null }))
vi.mock('./RequirementCoveragePanel', () => ({ RequirementCoveragePanel: () => null }))
vi.mock('@/features/telemetry/components/MostReadKnowledgePanel', () => ({
  MostReadKnowledgePanel: () => null,
}))

const { KnowledgePage } = await import('./KnowledgePage')

function Address() {
  const location = useLocation()
  return <div data-testid="address">{location.pathname}{location.search}</div>
}

function draw(initial: string = BASE) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrap = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>
      <TooltipProvider>{children}</TooltipProvider>
    </QueryClientProvider>
  )
  return render(
    <MemoryRouter initialEntries={[initial]}>
      <Routes>
        <Route
          path="/projects/:id/knowledge/:entryType?/:entryId?"
          element={<><KnowledgePage /><Address /></>}
        />
      </Routes>
    </MemoryRouter>,
    { wrapper: wrap },
  )
}

const card = (title: string) => within(screen.getByTestId(`card-${title}`))
const address = () => screen.getByTestId('address').textContent
const detail = () => screen.getByTestId('knowledge-detail')

/** Make `mut.mutate(arg, {onSuccess, onError})` answer at once. */
function answers(mut: Mut, outcome: { ok: unknown } | { err: Error }) {
  mut.mutate.mockImplementation((_arg: unknown, cb?: { onSuccess?: (r: unknown) => void; onError?: (e: Error) => void }) => {
    if ('ok' in outcome) cb?.onSuccess?.(outcome.ok)
    else cb?.onError?.(outcome.err)
  })
}

beforeEach(() => {
  for (const key of Object.keys(muts) as (keyof typeof muts)[]) muts[key] = newMut()
  world.entries = [item(A, 'Alpha'), item(B, 'Beta')]
  world.total = undefined
  world.hasMore = false
  world.byType = undefined
  preload.mockReset()
  createResult = null
  for (const fn of Object.values(toast)) vi.mocked(fn).mockReset()
})

describe('KnowledgePage — delete asks first, and says what happened', () => {
  it('a card delete opens the confirmation naming the entry, and confirming deletes it', async () => {
    answers(muts.delete, { ok: { already_deleted: false } })
    draw()
    fireEvent.click(card('Alpha').getByText('delete'))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Alpha')
    expect(dialog).toHaveTextContent('note')
    fireEvent.click(within(dialog).getByRole('button', { name: /delete entry/i }))
    expect(muts.delete.mutate).toHaveBeenCalledWith(A, expect.anything())
    expect(toast.success).toHaveBeenCalledWith('Knowledge entry deleted')
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('a card loaded after the first page is named by its own title', async () => {
    draw()
    world.entries = [item(A, 'Alpha'), item(B, 'Beta'), item('p1::knowledge/note/c', 'Gamma')]
    fireEvent.click(screen.getByRole('button', { name: /^select$/i }))
    fireEvent.click(screen.getByRole('button', { name: /^cancel$/i }))
    fireEvent.click(card('Gamma').getByText('delete'))
    expect(await screen.findByRole('dialog')).toHaveTextContent('Gamma')
  })

  it('a repeat delete says nothing changed', async () => {
    answers(muts.delete, { ok: { already_deleted: true } })
    draw()
    fireEvent.click(card('Alpha').getByText('delete'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /delete entry/i }))
    expect(toast.info).toHaveBeenCalledWith('Already in the trash — nothing changed')
  })

  it('a refused delete names the cause and closes the confirmation', async () => {
    answers(muts.delete, { err: new Error('not yours') })
    draw()
    fireEvent.click(card('Alpha').getByText('delete'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /delete entry/i }))
    expect(toast.error).toHaveBeenCalledWith('not yours')
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('deleting the open entry closes it and leaves the list address', async () => {
    answers(muts.delete, { ok: {} })
    draw(`${BASE}/note/a`)
    fireEvent.click(screen.getByText('panel-delete'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /delete entry/i }))
    await waitFor(() => expect(address()).toBe(BASE))
    expect(screen.queryByTestId('knowledge-detail')).toBeNull()
  })

  it('deleting another entry leaves the open one open (control)', async () => {
    answers(muts.delete, { ok: {} })
    draw(`${BASE}/note/a`)
    fireEvent.click(card('Beta').getByText('delete'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /delete entry/i }))
    expect(address()).toBe(`${BASE}/note/a`)
  })

  it('the confirmation cannot be dismissed while the delete is in flight', async () => {
    muts.delete.isPending = true
    draw()
    fireEvent.click(card('Alpha').getByText('delete'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.keyDown(dialog, { key: 'Escape' })
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })
})

describe('KnowledgePage — editing belongs to one entry', () => {
  it('a card edit opens that entry in edit mode', () => {
    draw()
    fireEvent.click(card('Alpha').getByText('edit'))
    expect(address()).toBe(`${BASE}/note/a`)
    expect(detail()).toHaveAttribute('data-editing', 'true')
  })

  it('opening another entry leaves edit mode', () => {
    draw()
    fireEvent.click(card('Alpha').getByText('edit'))
    fireEvent.click(card('Beta').getByText('open'))
    expect(address()).toBe(`${BASE}/note/b`)
    expect(detail()).toHaveAttribute('data-editing', 'false')
  })

  it('a save sends the fields, says so, and leaves edit mode', () => {
    answers(muts.update, { ok: { fixes: [] } })
    draw(`${BASE}/note/a`)
    fireEvent.click(screen.getByText('panel-edit'))
    fireEvent.click(screen.getByText('panel-save'))
    expect(muts.update.mutate).toHaveBeenCalledWith(
      { fqn: A, data: { title: 'New title' } }, expect.anything(),
    )
    expect(toast.success).toHaveBeenCalledWith('Knowledge entry updated')
    expect(detail()).toHaveAttribute('data-editing', 'false')
  })

  it('a save the server repaired says what it changed', () => {
    answers(muts.update, { ok: { fixes: [{ message: 'quoted a label' }, { message: 'closed a block' }] } })
    draw(`${BASE}/note/a`)
    fireEvent.click(screen.getByText('panel-edit'))
    fireEvent.click(screen.getByText('panel-save'))
    expect(toast.success).toHaveBeenCalledWith('Saved — the diagram was auto-repaired', {
      description: 'quoted a label\nclosed a block',
    })
  })

  it('a rejected save keeps the editor open with the server\'s reason', () => {
    answers(muts.update, { err: new Error('line 3 will not parse\nwrite it as A --> B') })
    draw(`${BASE}/note/a`)
    fireEvent.click(screen.getByText('panel-edit'))
    fireEvent.click(screen.getByText('panel-save'))
    expect(detail()).toHaveAttribute('data-editing', 'true')
    expect(screen.getByTestId('save-error')).toHaveTextContent('line 3 will not parse')
    expect(toast.error).toHaveBeenCalledWith('Not saved — the entry was rejected', {
      description: 'line 3 will not parse',
    })
  })

  it('cancel and a fresh edit both clear the last refusal; close clears it and leaves the list address', () => {
    answers(muts.update, { err: new Error('refused') })
    draw(`${BASE}/note/a`)
    fireEvent.click(screen.getByText('panel-edit'))
    fireEvent.click(screen.getByText('panel-save'))
    fireEvent.click(screen.getByText('panel-cancel'))
    expect(screen.getByTestId('save-error')).toHaveTextContent('')
    expect(detail()).toHaveAttribute('data-editing', 'false')
    fireEvent.click(screen.getByText('panel-edit'))
    fireEvent.click(screen.getByText('panel-save'))
    fireEvent.click(screen.getByText('panel-edit'))
    expect(screen.getByTestId('save-error')).toHaveTextContent('')
    fireEvent.click(screen.getByText('panel-save'))
    fireEvent.click(screen.getByText('panel-close'))
    expect(address()).toBe(BASE)
    fireEvent.click(card('Alpha').getByText('open'))
    expect(screen.getByTestId('save-error')).toHaveTextContent('')
  })

  it('opening the entry being edited again leaves edit mode', () => {
    draw()
    fireEvent.click(card('Alpha').getByText('edit'))
    fireEvent.click(card('Alpha').getByText('open'))
    expect(address()).toBe(`${BASE}/note/a`)
    expect(detail()).toHaveAttribute('data-editing', 'false')
  })

  it('the panel learns the card\'s title and whether it is deleted', () => {
    world.entries = [item(A, 'Alpha', { deleted_at: '2026-12-01T00:00:00Z' }), item(B, 'Beta')]
    draw(`${BASE}/note/a`)
    expect(detail()).toHaveAttribute('data-pending-title', 'Alpha')
    expect(detail()).toHaveAttribute('data-deleted', 'true')
    expect(detail()).toHaveAttribute('data-address', A)
  })
})

describe('KnowledgePage — restore and approve', () => {
  it('restore says restored, or that the entry was already live', () => {
    answers(muts.restore, { ok: { already_live: false } })
    const { unmount } = draw()
    fireEvent.click(card('Alpha').getByText('restore'))
    expect(muts.restore.mutate).toHaveBeenCalledWith(A, expect.anything())
    expect(toast.success).toHaveBeenCalledWith('Knowledge entry restored')
    unmount()
    answers(muts.restore, { ok: { already_live: true } })
    draw(`${BASE}/note/b`)
    fireEvent.click(screen.getByText('panel-restore'))
    expect(muts.restore.mutate).toHaveBeenLastCalledWith(B, expect.anything())
    expect(toast.info).toHaveBeenCalledWith('Already live — nothing to restore')
  })

  it('a refused restore names the cause', () => {
    answers(muts.restore, { err: new Error('gone for good') })
    draw()
    fireEvent.click(card('Alpha').getByText('restore'))
    expect(toast.error).toHaveBeenCalledWith('gone for good')
  })

  it('approve says approved, or names the refusal', () => {
    answers(muts.approve, { ok: {} })
    draw()
    fireEvent.click(card('Alpha').getByText('approve'))
    expect(muts.approve.mutate).toHaveBeenCalledWith(A, expect.anything())
    expect(toast.success).toHaveBeenCalledWith('Draft approved')
    answers(muts.approve, { err: new Error('not your draft') })
    fireEvent.click(card('Beta').getByText('approve'))
    expect(toast.error).toHaveBeenCalledWith('not your draft')
  })
})

describe('KnowledgePage — create', () => {
  it('a created entry is announced with its links; a link failure is a warning', async () => {
    muts.create.mutateAsync.mockResolvedValueOnce({ linked_count: 3 })
    draw()
    fireEvent.click(screen.getByText('create-stub'))
    await waitFor(() => expect(createResult).toEqual({ ok: true }))
    expect(toast.success).toHaveBeenCalledWith('Knowledge entry created. Linked to 3 entities.')
    muts.create.mutateAsync.mockResolvedValueOnce({ linked_count: 0, link_error: 'graph busy' })
    fireEvent.click(screen.getByText('create-stub'))
    await waitFor(() => expect(toast.warning).toHaveBeenCalledTimes(1))
  })

  it('a refused create hands the reason back to the dialog', async () => {
    muts.create.mutateAsync.mockRejectedValueOnce(new Error('title taken'))
    draw()
    fireEvent.click(screen.getByText('create-stub'))
    await waitFor(() => expect(createResult).toEqual({ ok: false, reason: 'title taken' }))
  })
})

describe('KnowledgePage — the diagram check', () => {
  const check = () => fireEvent.click(screen.getByRole('button', { name: /check diagrams/i }))

  it('nothing to check, and everything renders', () => {
    answers(muts.revalidate, { ok: { checked: 0, repaired: [], broken: [] } })
    draw()
    check()
    expect(toast.info).toHaveBeenCalledWith('No diagrams to check')
    answers(muts.revalidate, { ok: { checked: 4, repaired: [], broken: [] } })
    check()
    expect(toast.success).toHaveBeenCalledWith('All 4 diagrams render')
  })

  it('names the broken ones loudly and the repaired ones quietly', () => {
    answers(muts.revalidate, {
      ok: {
        checked: 5,
        broken: [
          { fqn: 'x', title: 'Flow', error: 'bad arrow\nmore' },
          { fqn: 'y', title: 'Map', error: 'no root' },
        ],
        repaired: [{ fqn: 'z', title: 'Seq', type: 'diagram', content: '', fixes: [{ message: 'quoted' }, { message: 'closed' }] }],
      },
    })
    draw()
    check()
    expect(toast.error).toHaveBeenCalledWith('2 diagrams still will not render', {
      description: 'Flow: bad arrow\nMap: no root', duration: 15000,
    })
    expect(toast.success).toHaveBeenCalledWith('Repaired 1 diagram', {
      description: 'Seq: quoted; closed', duration: 10000,
    })
  })

  it('one broken, two repaired — the plural follows the count', () => {
    answers(muts.revalidate, {
      ok: {
        checked: 3,
        broken: [{ fqn: 'x', title: 'Flow', error: 'bad' }],
        repaired: [
          { fqn: 'a', title: 'A', type: 'diagram', content: '', fixes: [] },
          { fqn: 'b', title: 'B', type: 'diagram', content: '', fixes: [] },
        ],
      },
    })
    draw()
    check()
    expect(vi.mocked(toast.error).mock.calls[0][0]).toBe('1 diagram still will not render')
    expect(vi.mocked(toast.success).mock.calls[0][0]).toBe('Repaired 2 diagrams')
  })

  it('a failed check says so with the server\'s reason', () => {
    answers(muts.revalidate, { err: new Error('renderer down') })
    draw()
    check()
    expect(toast.error).toHaveBeenCalledWith('Diagram check failed', { description: 'renderer down' })
  })
})

describe('KnowledgePage — copy to another project', () => {
  const selectButton = () => screen.getByRole('button', { name: /^select$/i })

  it('select mode closes the open entry, ticks cards, and copies what was ticked', () => {
    draw(`${BASE}/note/a`)
    fireEvent.click(selectButton())
    expect(address()).toBe(BASE)
    expect(screen.getByTestId('card-Alpha')).toHaveAttribute('data-selectable', 'true')
    fireEvent.click(card('Beta').getByText('check'))
    expect(screen.getByTestId('card-Beta')).toHaveAttribute('data-checked', 'true')
    expect(screen.getByText('1 selected')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /copy to project/i }))
    expect(screen.getByTestId('copy-fqns')).toHaveTextContent(B)
    fireEvent.click(screen.getByText('copied'))
    expect(screen.getByTestId('card-Alpha')).toHaveAttribute('data-selectable', 'false')
    expect(screen.queryByText('1 selected')).toBeNull()
  })

  it('a second tick unticks; Clear and Select all act on the loaded cards', () => {
    draw()
    fireEvent.click(selectButton())
    fireEvent.click(card('Alpha').getByText('check'))
    fireEvent.click(card('Alpha').getByText('check'))
    expect(screen.getByText('0 selected')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Select all' }))
    expect(screen.getByText('2 selected')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Clear' }))
    expect(screen.getByText('0 selected')).toBeInTheDocument()
  })

  it('"all" says it means the loaded page when more is left on the server', () => {
    world.total = 9
    world.hasMore = true
    draw()
    fireEvent.click(selectButton())
    expect(screen.getByRole('button', { name: 'Select all loaded (2 of 9)' })).toBeInTheDocument()
  })

  it('leaving select mode forgets the ticks', () => {
    draw()
    fireEvent.click(selectButton())
    fireEvent.click(card('Alpha').getByText('check'))
    fireEvent.click(screen.getByRole('button', { name: /^cancel$/i }))
    fireEvent.click(selectButton())
    expect(screen.getByText('0 selected')).toBeInTheDocument()
  })

  it('an entry opened during select mode does not draw the panel', () => {
    draw()
    fireEvent.click(selectButton())
    fireEvent.click(card('Alpha').getByText('open'))
    expect(address()).toBe(`${BASE}/note/a`)
    expect(screen.queryByTestId('knowledge-detail')).toBeNull()
    expect(screen.getByTestId('card-Alpha')).toHaveAttribute('data-selected', 'false')
  })
})

describe('KnowledgePage — addresses that name no entry', () => {
  it('a type without an id goes to the list', async () => {
    draw(`${BASE}/note`)
    await waitFor(() => expect(address()).toBe(BASE))
  })

  it('an empty base invites a first entry', () => {
    world.entries = []
    draw()
    expect(screen.getByText('No knowledge entries')).toBeInTheDocument()
    expect(screen.getByText(/Knowledge entries capture architectural decisions/)).toBeInTheDocument()
  })
})


describe('KnowledgePage — the diagram engine', () => {
  it('is fetched in the background when the listing holds diagrams', async () => {
    world.byType = { note: 1, diagram: 2 }
    draw()
    await waitFor(() => expect(preload).toHaveBeenCalledTimes(1))
  })

  it('is not fetched for a listing without diagrams (control)', async () => {
    draw()
    await new Promise((r) => setTimeout(r, 300))
    expect(preload).not.toHaveBeenCalled()
  })
})
