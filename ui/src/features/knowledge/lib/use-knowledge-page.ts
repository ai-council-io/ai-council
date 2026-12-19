// The Knowledge page's state and its calls to the server. The decisions and messages they apply
// live in ./knowledge-page.ts. The entry the page has open comes from its address, which
// KnowledgePage.tsx reads itself (`useEntryRoute`). Every card callback here keeps its identity
// across renders: the list is memoised, and a new callback would redraw every card (ADR-203).

import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from 'react'
import { toast } from 'sonner'
import { extractApiError } from '@/lib/api-errors'
import { preloadDiagramEngine } from '@/lib/diagram/engine'
import { useIsDark } from '@/lib/use-is-dark'
import type { SendResult } from '@/lib/send-result'
import type { KnowledgeCreateInput, KnowledgeFix, KnowledgeItem, KnowledgeListResponse } from '@/types/api'
import {
  useApproveKnowledge,
  useCreateKnowledge,
  useDeleteKnowledge,
  useKnowledgeDetail,
  useKnowledgePages,
  useMyDrafts,
  useRestoreKnowledge,
  useRevalidateKnowledge,
  useUpdateKnowledge,
  type KnowledgeDeleteResult,
  type WriterLine,
} from '../api/use-knowledge'
import { explainSearch } from './search-explanation'
import { listingBranch, type KnowledgeFilters } from './use-knowledge-filters'
import { createdToast } from './write-receipt'
import {
  announceDeleted,
  announceDiagramCheck,
  announceRejectedSave,
  announceSaved,
  whenIdle,
} from './knowledge-page'

type SelectEntry = (fqn: string | null) => void

/** The diagram engine is lazy chunks; fetched while idle, the first diagram opened draws at once. */
function useDiagramPreload(first: KnowledgeListResponse | undefined) {
  const tone = useIsDark() ? 'dark' : 'light'
  const listsDiagrams = (first?.by_type?.diagram ?? 0) > 0
  useEffect(() => {
    if (!listsDiagrams) return
    return whenIdle(() => {
      void preloadDiagramEngine(tone)
    })
  }, [listsDiagrams, tone])
}

/**
 * ONE question, a page at a time (ADR-203): the server orders, searches titles AND tags, and counts
 * the whole filter. "My drafts" reads EVERY branch — a draft lives wherever it was written.
 * `entryByFqnRef` lets card callbacks read the loaded entries without changing on each new page.
 */
export function useKnowledgeListing(projectId: string | undefined, filters: KnowledgeFilters, query: string) {
  const pages = useKnowledgePages(projectId, {
    typeFilter: filters.typeFilter,
    includeDeleted: filters.showDeleted,
    branch: listingBranch(filters),
    includeDrafts: filters.showDrafts,
    search: query,
    onlyMyDrafts: filters.showMyDrafts,
    onlyLineUnmeasured: filters.showUnmeasured,
    sortBy: filters.sortField,
    sortDesc: filters.sortDirection === 'desc',
  })
  const { data: myDrafts } = useMyDrafts(projectId)
  const { first, entries, loadMore } = pages
  const searchNotes = useMemo(() => explainSearch(query ? first : undefined, query), [first, query])
  const entryByFqn = useMemo(() => new Map(entries.map((e) => [e.fqn, e])), [entries])
  const entryByFqnRef = useRef(entryByFqn)
  useEffect(() => {
    entryByFqnRef.current = entryByFqn
  }, [entryByFqn])
  useDiagramPreload(first)
  const showMore = useCallback(() => {
    void loadMore()
  }, [loadMore])
  return { ...pages, myDraftCount: myDrafts?.total, searchNotes, entryByFqn, entryByFqnRef, showMore }
}

export type KnowledgeListing = ReturnType<typeof useKnowledgeListing>

/** A shared link can name an address this reader may not have: the server's sentence is shown. */
export function useEntryDetail(projectId: string | undefined, selectedFqn: string | null, line: WriterLine) {
  const { data, isLoading, error } = useKnowledgeDetail(projectId, selectedFqn, line)
  return {
    detail: data,
    isLoading,
    errorText: error ? extractApiError(error, 'Could not open this entry') : null,
  }
}

type UpdateMutation = ReturnType<typeof useUpdateKnowledge>
type UpdateData = Parameters<UpdateMutation['mutate']>[0]['data']

function useSaveEntry(
  updateMutation: UpdateMutation,
  setSaveError: (message: string | null) => void,
  setEditingFqn: (fqn: string | null) => void,
) {
  return useCallback(
    (fqn: string, data: UpdateData) => {
      setSaveError(null)
      updateMutation.mutate(
        { fqn, data },
        {
          onSuccess: (result) => {
            announceSaved((result?.fixes ?? []) as KnowledgeFix[])
            setEditingFqn(null)
          },
          onError: (err) => setSaveError(announceRejectedSave(err)),
        },
      )
    },
    [updateMutation, setSaveError, setEditingFqn],
  )
}

/**
 * Edit mode belongs to ONE entry, keyed by its address: a link or the browser's Back that opens
 * another entry cannot leave the editor open on the wrong one.
 */
export function useEntryEditing(
  projectId: string | undefined, line: WriterLine, selectedFqn: string | null, selectEntry: SelectEntry,
) {
  const updateMutation = useUpdateKnowledge(projectId, line)
  const [editingFqn, setEditingFqn] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)
  const handleSelect = useCallback((fqn: string) => {
    selectEntry(fqn)
    setEditingFqn(null)
  }, [selectEntry])
  const handleEdit = useCallback((fqn: string) => {
    selectEntry(fqn)
    setEditingFqn(fqn)
  }, [selectEntry])
  const leave = useCallback(() => {
    selectEntry(null)
    setEditingFqn(null)
  }, [selectEntry])
  const handleSave = useSaveEntry(updateMutation, setSaveError, setEditingFqn)
  return {
    editing: selectedFqn !== null && editingFqn === selectedFqn,
    saveError, isSaving: updateMutation.isPending, handleSelect, handleEdit, handleSave, leave,
    close: () => { leave(); setSaveError(null) },
    startEdit: () => { setSaveError(null); if (selectedFqn) setEditingFqn(selectedFqn) },
    cancelEdit: () => { setSaveError(null); setEditingFqn(null) },
  }
}

export type EntryEditing = ReturnType<typeof useEntryEditing>

export interface PendingDelete {
  fqn: string
  title: string
  type: string
}

/** What the person is told after a delete; either way the confirmation closes. */
function deleteOutcome(wasOpen: boolean, leaveEntry: () => void, done: () => void) {
  return {
    onSuccess: (result: KnowledgeDeleteResult) => {
      announceDeleted(result)
      if (wasOpen) leaveEntry()
      done()
    },
    onError: (err: unknown) => {
      toast.error(extractApiError(err, 'Failed to delete knowledge entry'))
      done()
    },
  }
}

/** Delete asks first. Deleting the open entry closes it; any other leaves the open one open. */
export function useEntryDeletion(
  projectId: string | undefined,
  line: WriterLine,
  entryByFqnRef: RefObject<Map<string, KnowledgeItem>>,
  selectedFqn: string | null,
  leaveEntry: () => void,
) {
  const deleteMutation = useDeleteKnowledge(projectId, line)
  const [pendingDelete, setPendingDelete] = useState<PendingDelete | null>(null)
  const handleDelete = useCallback((fqn: string) => {
    const entry = entryByFqnRef.current.get(fqn)
    setPendingDelete({ fqn, title: entry?.title ?? fqn, type: entry?.type ?? 'entry' })
  }, [entryByFqnRef])
  const confirmDelete = useCallback(() => {
    if (!pendingDelete) return
    const fqn = pendingDelete.fqn
    deleteMutation.mutate(fqn, deleteOutcome(selectedFqn === fqn, leaveEntry, () => setPendingDelete(null)))
  }, [pendingDelete, deleteMutation, selectedFqn, leaveEntry])
  return {
    pendingDelete, handleDelete, confirmDelete, isPending: deleteMutation.isPending,
    dismiss: () => { if (!deleteMutation.isPending) setPendingDelete(null) },
  }
}

export type EntryDeletion = ReturnType<typeof useEntryDeletion>

/** Restore and approve. `mutate` is stable across renders; the mutation object around it is not. */
export function useEntryLifecycle(projectId: string | undefined, line: WriterLine) {
  const restore = useRestoreKnowledge(projectId, line).mutate
  const approve = useApproveKnowledge(projectId, line).mutate
  const handleRestore = useCallback((fqn: string) => {
    restore(fqn, {
      onSuccess: (result) =>
        result?.already_live
          ? toast.info('Already live — nothing to restore')
          : toast.success('Knowledge entry restored'),
      onError: (err) => toast.error(extractApiError(err, 'Failed to restore knowledge entry')),
    })
  }, [restore])
  const handleApprove = useCallback((fqn: string) => {
    approve(fqn, {
      onSuccess: () => toast.success('Draft approved'),
      onError: (err) => toast.error(extractApiError(err, 'Failed to approve draft')),
    })
  }, [approve])
  return { handleRestore, handleApprove }
}

/** Create, and the diagram check over the whole base — the header's two actions. */
export function useKnowledgeActions(projectId: string | undefined, line: WriterLine) {
  const createMutation = useCreateKnowledge(projectId, line)
  const revalidateMutation = useRevalidateKnowledge(projectId)
  const handleCreate = useCallback(async (input: KnowledgeCreateInput): Promise<SendResult> => {
    try {
      const said = createdToast(await createMutation.mutateAsync(input))
      if (said.kind === 'warning') toast.warning(said.message)
      else toast.success(said.message)
      return { ok: true }
    } catch (err) {
      return { ok: false, reason: extractApiError(err, 'Failed to create knowledge entry') }
    }
  }, [createMutation])
  const handleRevalidate = useCallback(() => {
    revalidateMutation.mutate(undefined, {
      onSuccess: announceDiagramCheck,
      onError: (err) => toast.error('Diagram check failed', { description: extractApiError(err) }),
    })
  }, [revalidateMutation])
  return {
    handleCreate, handleRevalidate,
    creating: createMutation.isPending, checking: revalidateMutation.isPending,
  }
}

/** Select mode for "copy to project". Entering or leaving it closes the open entry. */
export function useCopySelection(leaveEntry: () => void) {
  const [selectionMode, setSelectionMode] = useState(false)
  const [selectedForCopy, setSelectedForCopy] = useState<Set<string>>(new Set())
  const [copyDialogOpen, setCopyDialogOpen] = useState(false)
  const toggleCopy = useCallback((fqn: string) => {
    setSelectedForCopy((prev) => {
      const next = new Set(prev)
      if (next.has(fqn)) next.delete(fqn)
      else next.add(fqn)
      return next
    })
  }, [])
  const toggleSelectionMode = useCallback(() => {
    setSelectionMode((m) => !m)
    setSelectedForCopy(new Set())
    leaveEntry()
  }, [leaveEntry])
  return {
    selectionMode, selectedForCopy, copyDialogOpen, setCopyDialogOpen, toggleCopy, toggleSelectionMode,
    selectAll: (entries: KnowledgeItem[]) => setSelectedForCopy(new Set(entries.map((e) => e.fqn))),
    clear: () => setSelectedForCopy(new Set()),
    copied: () => { setSelectedForCopy(new Set()); setSelectionMode(false) },
  }
}

export type CopySelection = ReturnType<typeof useCopySelection>

/** Everything the page's parts read, assembled once by KnowledgePage. */
export interface KnowledgePageModel {
  projectId: string | undefined
  canEdit: boolean
  selectedFqn: string | null
  filters: KnowledgeFilters
  query: string
  setQuery: (query: string) => void
  listing: KnowledgeListing
  detail: ReturnType<typeof useEntryDetail>
  editing: EntryEditing
  deletion: EntryDeletion
  lifecycle: ReturnType<typeof useEntryLifecycle>
  actions: ReturnType<typeof useKnowledgeActions>
  copy: CopySelection
}
