import { useState, useMemo, useCallback, type ReactNode } from 'react'
import { useNavigate, useParams } from 'react-router'
import { ListPane } from '@/components/common/ListPane'
import { SplitView, WorkPage, WorkPageHeader } from '@/components/common/WorkPage'
import { useListReturn } from '@/components/common/use-list-return'
import { useMediaQuery } from '@/lib/use-media-query'
import { Button } from '@/components/ui/button'
import { SearchInput } from '@/components/common/SearchInput'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { EmptyState } from '@/components/common/EmptyState'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ScrollText, RefreshCw, CheckSquare, Copy, Trash2 } from 'lucide-react'
import {
  useConventions,
  useConventionDetail,
  useCreateConvention,
  useUpdateConvention,
  useDeleteConvention,
  useRebindConventions,
  useApproveConvention,
  isStaleEdit,
} from '../api/use-conventions'
import { ConventionCard } from './ConventionCard'
import { ConventionDetailPanel, type SaveOutcome } from './ConventionDetailPanel'
import { CreateConventionDialog } from './CreateConventionDialog'
import { CopyToProjectDialog } from '@/features/transfer/components/CopyToProjectDialog'
import { cn } from '@/lib/utils'
import { toast } from 'sonner'
import {
  filterConventions,
  countDeleted,
  countDrafts,
  severityFacets,
  type SeverityFilter,
  type ConventionView,
} from '../lib/filter-conventions'
import type {
  ConventionCreateInput,
  ConventionItem,
  ConventionUpdateInput,
} from '../api/use-conventions'
import { extractApiError } from '@/lib/api-errors'
import { createdMessage, savedMessage } from '../lib/created-message'
import { conventionHref } from '../lib/convention-link'
import type { SendResult } from '@/lib/send-result'


const EMPTY: ConventionItem[] = []

/** What an empty list says, and the way out of it when filters emptied it. */
function emptyListCopy(
  view: ConventionView,
  filtersActive: boolean,
  noDraftsLeft: boolean,
): { title: string; description: string; clearLabel: string | null } {
  if (view === 'deleted') {
    return {
      title: 'Nothing deleted',
      description: 'Deleted rules land here, and they can be restored from here.',
      clearLabel: null,
    }
  }
  if (noDraftsLeft) {
    return {
      title: 'No drafts left',
      description:
        'Nothing you wrote in draft mode is waiting here. Approved drafts are in the rulebook.',
      clearLabel: 'Show all conventions',
    }
  }
  if (filtersActive) {
    return {
      title: 'No matching conventions',
      description: 'Try a different filter or search term.',
      clearLabel: 'Clear filters',
    }
  }
  return {
    title: 'No conventions',
    description:
      'Conventions are project rules that auto-bind to code entities. Create one to get started.',
    clearLabel: null,
  }
}

function useConventionSelection() {
  const { id: projectId, conventionSlug } = useParams<{ id: string; conventionSlug: string }>()
  const navigate = useNavigate()
  const selectedFqn = conventionSlug ? `${projectId}::convention/${conventionSlug}` : null
  const setSelectedFqn = useCallback((fqn: string | null) => {
    if (!projectId || fqn === selectedFqn) return
    const slug = fqn?.slice(`${projectId}::convention/`.length)
    void navigate(conventionHref(projectId, slug), { replace: true })
  }, [navigate, projectId, selectedFqn])
  return { projectId, selectedFqn, setSelectedFqn }
}

function useSuccessorName(conventions: ConventionItem[], fqn?: string | null) {
  return useMemo(() => {
    if (!fqn) return undefined
    return conventions.find((convention) => convention.fqn === fqn)?.name
  }, [conventions, fqn])
}

export function ConventionsPage() {
  const { projectId, selectedFqn, setSelectedFqn } = useConventionSelection()
  const listing = useConventions(projectId)
  const { data, isLoading, isFetching } = listing
  const createMutation = useCreateConvention(projectId)
  const updateMutation = useUpdateConvention(projectId)
  const deleteMutation = useDeleteConvention(projectId)
  const rebindMutation = useRebindConventions(projectId)
  const approveMutation = useApproveConvention(projectId)

  const conventions = data?.conventions ?? EMPTY
  const totalBindings = data?.total_bindings ?? 0

  const [severityFilter, setSeverityFilter] = useState<SeverityFilter>('all')
  const [view, setView] = useState<ConventionView>('current')
  const [draftsOnly, setDraftsOnly] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [editing, setEditing] = useState(false)
  const [pendingDelete, setPendingDelete] = useState<
    Pick<ConventionItem, 'fqn' | 'name' | 'is_draft'> | null
  >(null)
  // Multi-select "copy to project" mode.
  const [selectionMode, setSelectionMode] = useState(false)
  const [selectedForCopy, setSelectedForCopy] = useState<Set<string>>(new Set())
  const [copyDialogOpen, setCopyDialogOpen] = useState(false)

  const openId = selectionMode ? null : selectedFqn
  const wide = useMediaQuery('(min-width: 64rem)', true)
  const { viewportRef, headingRef, detailRef } = useListReturn(openId, wide, isFetching)
  const { data: selectedDetail, isLoading: detailLoading, error: detailError, refetch: refetchDetail } = useConventionDetail(
    projectId,
    selectedFqn,
  )

  const successorName = useSuccessorName(conventions, selectedDetail?.superseded_by_fqn)

  const filtered = useMemo(
    () =>
      filterConventions(conventions, {
        severity: severityFilter, search: searchQuery, view, draftsOnly,
      }),
    [conventions, severityFilter, searchQuery, view, draftsOnly],
  )
  const deletedCount = useMemo(() => countDeleted(conventions), [conventions])
  // The chips over the rulebook, base/scope: the rulebook decides WHICH chips exist, what the
  // other chip leaves decides the number on each — so a chip reads 0 instead of vanishing.
  // The search box narrows the list, not the chips, as it always has.
  const rulebook = useMemo(
    () => filterConventions(conventions, { severity: 'all', search: '', view: 'current' }),
    [conventions],
  )
  const sevFacets = useMemo(
    () =>
      severityFacets(
        rulebook,
        filterConventions(rulebook, { severity: 'all', search: '', view: 'current', draftsOnly }),
      ),
    [rulebook, draftsOnly],
  )
  const draftsInRulebook = useMemo(() => countDrafts(rulebook), [rulebook])
  const draftsInScope = useMemo(
    () =>
      countDrafts(
        filterConventions(rulebook, { severity: severityFilter, search: '', view: 'current' }),
      ),
    [rulebook, severityFilter],
  )

  const handleDelete = useCallback(
    (fqn: string) => {
      const convention = conventions.find((item) => item.fqn === fqn)
      if (convention) setPendingDelete(convention)
    },
    [conventions],
  )

  // Restore = switch it back on. Deliberately reuses the update mutation rather
  // than a new endpoint: `enabled` is the only thing a deletion changed, and the
  // node kept its bindings, so the rule comes back exactly as it was.
  const handleRestore = useCallback(
    (fqn: string) => {
      updateMutation.mutate(
        { fqn, data: { enabled: true } },
        {
          onSuccess: () => toast.success('Convention restored'),
          onError: (err) => toast.error(extractApiError(err, 'Failed to restore convention')),
        },
      )
    },
    [updateMutation],
  )

  const confirmDelete = useCallback(() => {
    if (!pendingDelete) return
    const fqn = pendingDelete.fqn
    deleteMutation.mutate(fqn, {
      onSuccess: () => {
        toast.success('Convention deleted')
        if (selectedFqn === fqn) {
          setSelectedFqn(null)
          setEditing(false)
        }
        setPendingDelete(null)
      },
      onError: (err) => {
        toast.error(extractApiError(err, 'Failed to delete convention'))
        setPendingDelete(null)
      },
    })
  }, [pendingDelete, deleteMutation, selectedFqn, setSelectedFqn])

  const handleSelect = useCallback((fqn: string) => {
    setSelectedFqn(fqn)
    setEditing(false)
  }, [setSelectedFqn])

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
    setSelectedFqn(null)
    setEditing(false)
  }, [setSelectedFqn])

  const handleEdit = useCallback((fqn: string) => {
    setSelectedFqn(fqn)
    setEditing(true)
  }, [setSelectedFqn])

  const handleSave = useCallback(
    async (fqn: string, payload: ConventionUpdateInput): Promise<SaveOutcome> => {
      try {
        const saved = await updateMutation.mutateAsync({ fqn, data: payload })
        toast.success(savedMessage('updated', saved.scope, saved.bound_count ?? 0, saved.glob_preview))
        setEditing(false)
        return { ok: true }
      } catch (err) {
        const reason = extractApiError(err, 'Failed to update convention')
        // A stale edit (ADR-148) is the form's to explain — it keeps the person's text and shows
        // the current version beside it. A toast on top would say the same thing twice.
        if (isStaleEdit(err)) return { ok: false, conflict: true, reason }
        toast.error(reason)
        return { ok: false, conflict: false, reason }
      }
    },
    [updateMutation],
  )

  const handleApprove = useCallback(
    (fqn: string) => {
      approveMutation.mutate(fqn, {
        onSuccess: () => toast.success('Draft convention approved'),
        // The server's sentence, not a stock one: "Convention not found" and "Only the draft
        // owner can approve" are different problems with different fixes, and the stock toast
        // hid which one a person had hit (it hid the 2026-09-23 production 404 entirely).
        onError: (err) => toast.error(extractApiError(err, 'Failed to approve convention')),
      })
    },
    [approveMutation],
  )

  const handleCreate = useCallback(
    async (input: ConventionCreateInput): Promise<SendResult> => {
      try {
        const result = await createMutation.mutateAsync(input)
        toast.success(createdMessage(input.scope, result.bound_count ?? 0, result.glob_preview))
        return { ok: true }
      } catch (err) {
        return { ok: false, reason: extractApiError(err, 'Failed to create convention') }
      }
    },
    [createMutation],
  )

  const totalCount = data?.total ?? 0
  // The payload carries deletions the current view hides, so "is this list
  // narrowed?" has to be asked against the view's own population — otherwise the
  // header reads "59 of 59 conventions" the moment a single rule is deleted.
  const viewTotal = view === 'deleted' ? deletedCount : totalCount
  const showingFiltered = filtered.length !== viewTotal
  const emptyCopy = emptyListCopy(
    view,
    Boolean(searchQuery) || severityFilter !== 'all' || draftsOnly,
    draftsOnly && draftsInRulebook === 0,
  )
  const clearFilters = () => {
    setSeverityFilter('all')
    setSearchQuery('')
    setDraftsOnly(false)
  }

  const tools = (
    <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
      <SearchInput
        size="sm"
        placeholder="Filter by name, category or text..."
        value={searchQuery}
        onValueChange={setSearchQuery}
        className="w-full sm:w-64"
      />
      <Button
        variant={selectionMode ? 'secondary' : 'outline'}
        size="sm"
        onClick={toggleSelectionMode}
        className="gap-1"
      >
        <CheckSquare className="h-3.5 w-3.5" />
        {selectionMode ? 'Cancel' : 'Select'}
      </Button>
      <Button
        variant="outline"
        size="sm"
        onClick={() =>
          rebindMutation.mutate(undefined, {
            onSuccess: (result) => {
              toast.success(
                `Rebound ${result.conventions_processed} conventions (${result.total_bindings} bindings)`,
              )
            },
            onError: (err) =>
              toast.error(extractApiError(err, 'Failed to rebind conventions')),
          })
        }
        disabled={rebindMutation.isPending}
        className="gap-1"
      >
        <RefreshCw
          className={`h-3.5 w-3.5 ${rebindMutation.isPending ? 'animate-spin' : ''}`}
        />
        Rebind
      </Button>
      <CreateConventionDialog onSubmit={handleCreate} isPending={createMutation.isPending} />
    </div>
  )
  const header = (
    <WorkPageHeader title="Conventions" icon={<ScrollText className="h-5 w-5 shrink-0" />}
      detailOpen={!!openId} focusRef={headingRef} tools={tools}>

      {/* Toolbar. Gated on either population: if every rule were deleted the
          rulebook count would be 0, and gating on it alone would hide the only
          route to the deletions. */}
      {(totalCount > 0 || deletedCount > 0) && (
        <div className="flex items-center gap-3 text-sm text-muted-foreground flex-wrap">
          <span>
            {showingFiltered
              ? `${filtered.length} of ${viewTotal} ${view === 'deleted' ? 'deleted' : 'conventions'}`
              : `${viewTotal} ${view === 'deleted' ? 'deleted' : 'conventions'}`}
          </span>

          {/* The severity chips count the rulebook, so they belong to that view
              only. Left visible over the bin they would describe a population
              that is not on screen — and a severity filter carried into the bin
              would narrow it with no visible control, which is why switching
              views clears it. */}
          {view === 'current' && (
            <>
              <Button
                size="sm"
                aria-pressed={severityFilter === 'all'}
                variant={severityFilter === 'all' ? 'default' : 'outline'}
                className="h-7 px-2 text-xs"
                onClick={() => setSeverityFilter('all')}
              >
                All
              </Button>
              {sevFacets.map(({ severity: sev, count }) => (
                <Button
                  key={sev}
                  size="sm"
                  aria-pressed={severityFilter === sev}
                  variant={severityFilter === sev ? 'default' : 'outline'}
                  className="h-7 px-2 text-xs"
                  onClick={() =>
                    setSeverityFilter(severityFilter === sev ? 'all' : sev)
                  }
                >
                  {count} {sev}
                </Button>
              ))}
              {/* Shown while the rulebook holds a draft, and while pressed even after the last
                  one is approved: an active filter never disappears from under its list. */}
              {(draftsInRulebook > 0 || draftsOnly) && (
                <Button
                  size="sm"
                  aria-pressed={draftsOnly}
                  variant="outline"
                  title="Rules you wrote in draft mode. Only you see them until you approve them."
                  className={cn(
                    'h-7 px-2 text-xs',
                    draftsOnly
                      ? 'border-transparent bg-amber-500 text-amber-950 hover:bg-amber-500/90'
                      : 'border-amber-500/40 text-amber-600 dark:text-amber-400',
                  )}
                  onClick={() => setDraftsOnly(!draftsOnly)}
                >
                  {draftsInScope} {draftsInScope === 1 ? 'draft' : 'drafts'}
                </Button>
              )}
            </>
          )}

          {deletedCount > 0 && (
            <Button
              variant="ghost"
              size="sm"
              className={cn(
                'h-6 gap-1.5 px-2 text-xs',
                view === 'deleted'
                  ? 'bg-destructive/10 text-destructive hover:bg-destructive/15 hover:text-destructive'
                  : 'text-muted-foreground',
              )}
              onClick={() => {
                setView(view === 'deleted' ? 'current' : 'deleted')
                setSeverityFilter('all')
                setDraftsOnly(false)
                setSelectedFqn(null)
              }}
              aria-pressed={view === 'deleted'}
            >
              <Trash2 className="h-3.5 w-3.5" />
              {view === 'deleted' ? 'Back to rulebook' : `${deletedCount} deleted`}
            </Button>
          )}

          {view === 'current' && (
            <span className="ml-auto">{totalBindings} entity bindings</span>
          )}
        </div>
      )}

      {selectionMode && (
        <div className="flex items-center gap-2 rounded-md border bg-muted/40 px-3 py-2 text-sm">
          <span className="text-muted-foreground">
            {selectedForCopy.size} selected
          </span>
          <Button
            variant="ghost"
            size="sm"
            className="h-7 text-xs"
            onClick={() => setSelectedForCopy(new Set(filtered.map((c) => c.fqn)))}
          >
            Select all{showingFiltered ? ' (filtered)' : ''}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            className="h-7 text-xs"
            onClick={() => setSelectedForCopy(new Set())}
            disabled={selectedForCopy.size === 0}
          >
            Clear
          </Button>
          <Button
            size="sm"
            className="ml-auto h-7 gap-1 text-xs"
            onClick={() => setCopyDialogOpen(true)}
            disabled={selectedForCopy.size === 0}
          >
            <Copy className="h-3.5 w-3.5" />
            Copy to project…
          </Button>
        </div>
      )}
    </WorkPageHeader>
  )

  const list = (
    <ListPane label="Conventions list" viewportRef={viewportRef} busy={isLoading}>
      <ConventionListContents listing={listing} empty={filtered.length === 0} copy={emptyCopy} onClear={clearFilters}>
        <div className={openId ? 'space-y-2' : 'space-y-3'}>
          {filtered.map((convention) => (
            <ConventionCard key={convention.fqn} convention={convention} selected={convention.fqn === openId}
              compact={!!openId} onSelect={handleSelect} onEdit={handleEdit} onDelete={handleDelete}
              onApprove={handleApprove} selectable={selectionMode} checked={selectedForCopy.has(convention.fqn)}
              onToggleCheck={toggleCopy} />
          ))}
        </div>
      </ConventionListContents>
    </ListPane>
  )

  const detail = openId && (
    <ConventionDetailPanel
      detail={selectedDetail}
      isLoading={detailLoading}
      error={detailError}
      onRetry={() => void refetchDetail()}
      focusRef={detailRef}
      editing={editing}
      isSaving={updateMutation.isPending}
      onClose={() => {
        setSelectedFqn(null)
        setEditing(false)
      }}
      onStartEdit={() => setEditing(true)}
      onCancelEdit={() => setEditing(false)}
      onSave={handleSave}
      onRestore={selectedDetail?.deleted_at ? () => handleRestore(selectedDetail.fqn) : undefined}
      successorName={successorName}
      onOpenSuccessor={handleSelect}
      onDelete={() => {
        if (selectedDetail) setPendingDelete(selectedDetail)
      }}
    />
  )

  return (
    <WorkPage header={header}>
      <SplitView list={list} detail={detail} />
      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null)
        }}
        title="Delete this convention?"
        description={
          pendingDelete?.is_draft
            ? 'The draft will be permanently removed from the project.'
            : 'The convention will stop reaching agents. You can restore it from the deleted list.'
        }
        itemHint="Convention"
        itemName={pendingDelete?.name}
        confirmLabel="Delete convention"
        reversibilityNote={pendingDelete?.is_draft ? 'This cannot be undone.' : undefined}
        isPending={deleteMutation.isPending}
        onConfirm={confirmDelete}
      />

      <CopyToProjectDialog
        open={copyDialogOpen}
        onOpenChange={setCopyDialogOpen}
        sourceProjectId={projectId}
        itemKind="conventions"
        selectedFqns={Array.from(selectedForCopy)}
        onCopied={() => {
          setSelectedForCopy(new Set())
          setSelectionMode(false)
        }}
      />
    </WorkPage>
  )
}

function ConventionListContents({ listing, empty, copy, onClear, children }: Readonly<{
  listing: ReturnType<typeof useConventions>
  empty: boolean
  copy: ReturnType<typeof emptyListCopy>
  onClear: () => void
  children: ReactNode
}>) {
  if (listing.isLoading) return <LoadingSpinner />
  if (listing.isError && !listing.data) {
    return (
      <EmptyState icon={<ScrollText />} title="Conventions could not be loaded"
        description={extractApiError(listing.error, 'Try again.')}
        action={<Button variant="outline" onClick={() => void listing.refetch()}>Retry</Button>} />
    )
  }
  if (!empty) return children
  return (
    <EmptyState icon={<ScrollText className="h-12 w-12" />} title={copy.title}
      description={copy.description} action={copy.clearLabel && (
        <Button variant="outline" size="sm" onClick={onClear}>{copy.clearLabel}</Button>
      )} />
  )
}

export default ConventionsPage
