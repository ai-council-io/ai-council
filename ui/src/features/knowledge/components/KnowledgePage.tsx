import { useCallback, useEffect, useRef, useState } from 'react'
import { Navigate, useNavigate, useParams, useSearchParams } from 'react-router'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { ENTRY_PARAM, entryAddress, redirectFor, selectionHref } from '../lib/entry-link'
import { paneClasses } from '../lib/knowledge-page'
import { useKnowledgeFilters, writerLine } from '../lib/use-knowledge-filters'
import {
  useCopySelection,
  useEntryDeletion,
  useEntryDetail,
  useEntryEditing,
  useEntryLifecycle,
  useKnowledgeActions,
  useKnowledgeListing,
  type KnowledgePageModel,
} from '../lib/use-knowledge-page'
import { ListPane, PageHeader } from './KnowledgePageList'
import { CopyDialog, DeleteConfirmation, EntryPane } from './KnowledgePageDetail'

// The Knowledge page: a list of entries and the one open beside it. The open entry is the
// page's address and is read here; the rest of its state and calls live in
// lib/use-knowledge-page.ts, its parts in KnowledgePageList.tsx and KnowledgePageDetail.tsx.

/**
 * `/projects/<id>/knowledge/<type>/<id>` — the last two are the open entry (ADR-203). A selected
 * entry IS its address: the knowledge review's journal and the requirement-coverage panel link
 * here, and a person copies it to a teammate. `useNavigate` is stable under the data router the
 * app runs on, but NOT under `MemoryRouter` (the page's tests); reading it and the current
 * parameters through refs keeps `selectEntry` — and every memoised card's `onSelect` — stable
 * across a selection, the property `knowledge-responsiveness` measures. Opening entries is
 * browsing, not pages to go back through: every move replaces the address.
 */
function useEntryRoute() {
  const { id: projectId, entryType, entryId } = useParams<{ id: string; entryType?: string; entryId?: string }>()
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const legacyEntry = searchParams.get(ENTRY_PARAM)
  const selectedFqn = entryType && entryId ? entryAddress(projectId, entryType, entryId) : legacyEntry || null
  const navigateRef = useRef(navigate)
  const searchParamsRef = useRef(searchParams)
  useEffect(() => {
    navigateRef.current = navigate
    searchParamsRef.current = searchParams
  }, [navigate, searchParams])
  const selectEntry = useCallback((fqn: string | null) => {
    navigateRef.current(selectionHref(projectId, fqn, searchParamsRef.current), { replace: true })
  }, [projectId])
  return { projectId, selectedFqn, selectEntry, redirect: redirectFor(projectId, entryType, entryId, searchParams) }
}

function useKnowledgePageModel(route: ReturnType<typeof useEntryRoute>): KnowledgePageModel {
  const { projectId, selectedFqn, selectEntry } = route
  const filters = useKnowledgeFilters()
  // What the SERVER has been asked. The box keeps the text a person is typing to itself
  // (`DebouncedSearchBox`): a keystroke must not re-render this page, let alone its cards.
  const [query, setQuery] = useState('')
  const listing = useKnowledgeListing(projectId, filters, query)
  // A person has no working tree: the branch the page reads is the line it writes from (BR-1.4).
  const line = writerLine(filters)
  const editing = useEntryEditing(projectId, line, selectedFqn, selectEntry)
  return {
    projectId, selectedFqn, filters, query, setQuery, listing, editing,
    detail: useEntryDetail(projectId, selectedFqn, line),
    deletion: useEntryDeletion(projectId, line, listing.entryByFqnRef, selectedFqn, editing.leave),
    lifecycle: useEntryLifecycle(projectId, line),
    actions: useKnowledgeActions(projectId, line),
    copy: useCopySelection(editing.leave),
  }
}

/**
 * The list is the SAME element with or without the open entry (ADR-203): below `lg` it and the
 * header step aside while an entry is open (`paneClasses`), and nothing is unmounted. The list and
 * the entry each own a scroll area, so opening an entry does not scroll the page.
 */
function KnowledgeLayout({ page }: { page: KnowledgePageModel }) {
  const beside = page.selectedFqn !== null && !page.copy.selectionMode
  const panes = paneClasses(beside)
  return (
    <div className="flex h-full flex-col overflow-hidden">
      <PageHeader page={page} className={panes.header} />
      <div className="min-h-0 flex-1">
        <div className="flex h-full gap-4 overflow-hidden px-4 py-3 lg:px-6 lg:py-6">
          <ListPane page={page} beside={beside} className={panes.list} />
          {beside && <EntryPane page={page} />}
        </div>
      </div>
      <DeleteConfirmation deletion={page.deletion} />
      <CopyDialog page={page} />
    </div>
  )
}

export function KnowledgePage() {
  const route = useEntryRoute()
  const page = useKnowledgePageModel(route)
  if (route.redirect) return <Navigate to={route.redirect} replace />
  if (page.listing.isLoading) {
    return (
      <div className="flex items-center justify-center h-64">
        <LoadingSpinner />
      </div>
    )
  }
  return <KnowledgeLayout page={page} />
}

export default KnowledgePage
