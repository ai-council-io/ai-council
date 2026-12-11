import { memo } from 'react'
import { BookOpen } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/common/EmptyState'
import { ShowMoreRows } from '@/components/common/ShowMoreRows'
import { cn } from '@/lib/utils'
import type { KnowledgeItem } from '@/types/api'
import { emptyListDescription, listingFigures, NO_SELECTION, selectAllLabel } from '../lib/knowledge-page'
import type { KnowledgePageModel } from '../lib/use-knowledge-page'
import { KnowledgeCard } from './KnowledgeCard'
import { KnowledgeHeader, SelectionBar } from './KnowledgeHeader'
import { MyDraftsToggle } from './MyDraftsToggle'

interface PageProps {
  page: KnowledgePageModel
}

interface KnowledgeListProps {
  entries: KnowledgeItem[]
  selectedFqn: string | null
  selectable: boolean
  checkedFqns: ReadonlySet<string>
  /** Beside the detail panel: tighter rhythm, inset so a selected card's ring is not clipped. */
  beside: boolean
  total: number
  hasMore: boolean
  isLoadingMore: boolean
  onShowMore: () => void
  onSelect: (fqn: string) => void
  onDelete: (fqn: string) => void
  onEdit: (fqn: string) => void
  onRestore: (fqn: string) => void
  onApprove: (fqn: string) => void
  onToggleCheck: (fqn: string) => void
}

/**
 * The loaded pages of entries, and the foot that loads the next one.
 *
 * ONE element in both layouts (ADR-203). The page used to render the list in two different
 * branches of its JSX — full width, and beside the detail panel — so opening an entry unmounted
 * every card and mounted it again: ~3.5 s of frozen page on keycloak (2026-10-12). Now opening an
 * entry changes the classes around this list and `selected` on two cards.
 */
const KnowledgeList = memo(function KnowledgeList({
  entries,
  selectedFqn,
  selectable,
  checkedFqns,
  beside,
  total,
  hasMore,
  isLoadingMore,
  onShowMore,
  onSelect,
  onDelete,
  onEdit,
  onRestore,
  onApprove,
  onToggleCheck,
}: Readonly<KnowledgeListProps>) {
  return (
    // `p-1` beside the panel insets the cards so a selected card's `ring-2` and the card shadow
    // aren't clipped by the scroll container's overflow.
    <div className={beside ? 'space-y-2 p-1 pr-3' : 'space-y-3'}>
      {entries.map((entry) => (
        <KnowledgeCard
          key={entry.fqn}
          entry={entry}
          selected={entry.fqn === selectedFqn}
          onSelect={onSelect}
          onDelete={onDelete}
          onEdit={onEdit}
          onRestore={onRestore}
          onApprove={onApprove}
          selectable={selectable}
          checked={selectable && checkedFqns.has(entry.fqn)}
          onToggleCheck={onToggleCheck}
        />
      ))}
      {/* A page that is a part of the filter says so, and offers the next one. */}
      <ShowMoreRows
        shown={entries.length}
        total={total}
        hidden={hasMore ? Math.max(total - entries.length, 1) : 0}
        onShowMore={onShowMore}
        loading={isLoadingMore}
      />
    </div>
  )
})

function CopyBar({ page }: PageProps) {
  const { copy, listing } = page
  const { filteredTotal, showingFiltered } = listingFigures(listing.first, page.query, page.filters.typeFilter)
  return (
    <SelectionBar
      count={copy.selectedForCopy.size}
      selectAllLabel={selectAllLabel(listing.hasMore, listing.entries.length, filteredTotal, showingFiltered)}
      onSelectAll={() => copy.selectAll(listing.entries)}
      onClear={copy.clear}
      onCopy={() => copy.setCopyDialogOpen(true)}
    />
  )
}

/** Header, toolbar and the panels about the base stay pinned; on a phone most of it folds (KR-48). */
export function PageHeader({ page, className }: PageProps & { className: string }) {
  const { listing, actions, copy } = page
  return (
    <KnowledgeHeader
      className={className}
      projectId={page.projectId}
      filters={page.filters}
      first={listing.first}
      query={page.query}
      onCommitQuery={page.setQuery}
      searchNotes={listing.searchNotes}
      myDraftCount={listing.myDraftCount}
      actions={{
        selecting: copy.selectionMode,
        onToggleSelect: copy.toggleSelectionMode,
        checking: actions.checking,
        onCheckDiagrams: actions.handleRevalidate,
        creating: actions.creating,
        onCreate: actions.handleCreate,
      }}
      selectionBar={copy.selectionMode && <CopyBar page={page} />}
    />
  )
}

/** The toolbar hides with an empty listing, and with it the toggle that led here: this carries the way back. */
function NoDraftsLeft({ onShowAll }: { onShowAll: () => void }) {
  return (
    <EmptyState
      icon={<BookOpen className="h-12 w-12" />}
      title="No drafts left"
      description="Nothing you wrote in draft mode is waiting in this project. Approved drafts are in the ordinary list."
      action={
        <Button variant="outline" size="sm" onClick={onShowAll}>
          Show all entries
        </Button>
      }
    />
  )
}

/**
 * An empty view hides the toolbar, and with it the only way to drafts the viewer wrote on another
 * branch — the case where they are most needed — so the empty state offers it.
 */
function EmptyList({ page }: PageProps) {
  const { filters, listing, query } = page
  const { baseTotal } = listingFigures(listing.first, query, filters.typeFilter)
  if (filters.showMyDrafts && baseTotal === 0) return <NoDraftsLeft onShowAll={filters.toggleMyDrafts} />
  return (
    <EmptyState
      icon={<BookOpen className="h-12 w-12" />}
      title={query ? 'No matching entries' : 'No knowledge entries'}
      description={emptyListDescription(query, listing.searchNotes.length)}
      action={
        !filters.showMyDrafts && baseTotal === 0 ? (
          <MyDraftsToggle count={listing.myDraftCount} active={false} onToggle={filters.toggleMyDrafts} />
        ) : undefined
      }
    />
  )
}

function LoadedList({ page, beside }: PageProps & { beside: boolean }) {
  const { listing, editing, deletion, lifecycle, copy } = page
  return (
    <KnowledgeList
      entries={listing.entries}
      selectedFqn={beside ? page.selectedFqn : null}
      selectable={copy.selectionMode}
      checkedFqns={copy.selectionMode ? copy.selectedForCopy : NO_SELECTION}
      beside={beside}
      total={listingFigures(listing.first, page.query, page.filters.typeFilter).filteredTotal}
      hasMore={listing.hasMore}
      isLoadingMore={listing.isLoadingMore}
      onShowMore={listing.showMore}
      onSelect={editing.handleSelect}
      onDelete={deletion.handleDelete}
      onEdit={editing.handleEdit}
      onRestore={lifecycle.handleRestore}
      onApprove={lifecycle.handleApprove}
      onToggleCheck={copy.toggleCopy}
    />
  )
}

/** The list keeps its own scroll; the rows belong to the previous search until the new answer lands. */
export function ListPane({ page, beside, className }: PageProps & { beside: boolean; className: string }) {
  const { isRefreshing, entries } = page.listing
  return (
    <div data-testid="knowledge-list"
      className={cn('min-h-0 overflow-y-auto transition-opacity', className, isRefreshing && 'opacity-60')}
      aria-busy={isRefreshing || undefined}
    >
      {entries.length === 0 ? <EmptyList page={page} /> : <LoadedList page={page} beside={beside} />}
    </div>
  )
}
