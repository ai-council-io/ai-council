import { useCallback, useEffect, useRef, useState } from 'react'
import { Navigate, useNavigate, useParams, useSearchParams } from 'react-router'
import { useMediaQuery } from '@/lib/use-media-query'
import { MostReadKnowledgePanel } from '@/features/telemetry/components/MostReadKnowledgePanel'
import { useProject } from '@/features/projects/api/use-project'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { SplitView, WorkPage } from '@/components/common/WorkPage'
import { ENTRY_PARAM, entryAddress, redirectFor, selectionHref } from '../lib/entry-link'
import { listingBranch, useKnowledgeFilters, writerLine } from '../lib/use-knowledge-filters'
import { useListReturn } from '@/components/common/use-list-return'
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
import { KnowledgeListPane, KnowledgePageHeader } from './KnowledgePageList'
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
  const { data: project } = useProject(projectId)
  const canOnProject = useCanOnProject()
  const filters = useKnowledgeFilters()
  // What the SERVER has been asked. The box keeps the text a person is typing to itself
  // (`DebouncedSearchBox`): a keystroke must not re-render this page, let alone its cards.
  const [query, setQuery] = useState('')
  const listing = useKnowledgeListing(projectId, filters, query)
  // A person has no working tree: the branch the page reads is the line it writes from (BR-1.4).
  const line = writerLine(filters)
  const editing = useEntryEditing(projectId, line, selectedFqn, selectEntry)
  return {
    projectId, canEdit: canOnProject(project, 'knowledge', 'edit'), selectedFqn, filters, query, setQuery, listing, editing,
    detail: useEntryDetail(projectId, selectedFqn, line),
    deletion: useEntryDeletion(projectId, line, listing.entryByFqnRef, selectedFqn, editing.leave),
    lifecycle: useEntryLifecycle(projectId, line),
    actions: useKnowledgeActions(projectId, line),
    copy: useCopySelection(editing.leave),
  }
}

/**
 * The list stays mounted at every width (ADR-203).
 */
function KnowledgeLayout({ page }: { page: KnowledgePageModel }) {
  const wide = useMediaQuery('(min-width: 64rem)', true)
  const openId = page.copy.selectionMode ? null : page.selectedFqn
  const { viewportRef, headingRef, detailRef } = useListReturn(openId, wide, page.listing.isLoading || page.listing.isRefreshing)
  const [mostReadOpen, setMostReadOpen] = useState(false)
  const mostRead = (
    <MostReadKnowledgePanel
      projectId={page.projectId ?? ''}
      branch={listingBranch(page.filters)}
      disclosure={{ open: mostReadOpen, setOpen: setMostReadOpen }}
    />
  )
  const header = <KnowledgePageHeader page={page} detailOpen={!!openId} wide={wide} mostRead={wide ? null : mostRead} focusRef={headingRef} />
  const list = <KnowledgeListPane page={page} beside={!!openId} viewportRef={viewportRef} mostRead={wide ? mostRead : null} />
  return (
    <WorkPage header={header}>
      <SplitView list={list} detail={openId ? <EntryPane page={page} focusRef={detailRef} /> : null} />
      {page.canEdit && <DeleteConfirmation deletion={page.deletion} />}
      <CopyDialog page={page} />
    </WorkPage>
  )
}

export function KnowledgePage() {
  const route = useEntryRoute()
  const page = useKnowledgePageModel(route)
  if (route.redirect) return <Navigate to={route.redirect} replace />
  return <KnowledgeLayout key={page.projectId} page={page} />
}

export default KnowledgePage
