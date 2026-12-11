import { useState, useMemo, useCallback } from 'react'
import { useParams } from 'react-router'
import { Badge } from '@/components/ui/badge'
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

export function ConventionsPage() {
  const { id: projectId } = useParams<{ id: string }>()
  const { data, isLoading } = useConventions(projectId)
  const createMutation = useCreateConvention(projectId)
  const updateMutation = useUpdateConvention(projectId)
  const deleteMutation = useDeleteConvention(projectId)
  const rebindMutation = useRebindConventions(projectId)
  const approveMutation = useApproveConvention(projectId)

  const conventions = data?.conventions ?? EMPTY
  const totalBindings = data?.total_bindings ?? 0

  const [severityFilter, setSeverityFilter] = useState<SeverityFilter>('all')
  const [view, setView] = useState<ConventionView>('current')
  // The viewer's own drafts (ADR-167): the server lists a draft to its author alone.
  const [draftsOnly, setDraftsOnly] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [selectedFqn, setSelectedFqn] = useState<string | null>(null)
  const [editing, setEditing] = useState(false)
  const [pendingDelete, setPendingDelete] = useState<
    { fqn: string; name: string; boundCount: number } | null
  >(null)
  // Multi-select "copy to project" mode.
  const [selectionMode, setSelectionMode] = useState(false)
  const [selectedForCopy, setSelectedForCopy] = useState<Set<string>>(new Set())
  const [copyDialogOpen, setCopyDialogOpen] = useState(false)

  const { data: selectedDetail, isLoading: detailLoading } = useConventionDetail(
    projectId,
    selectedFqn,
  )

  // A retired convention names its successor by FQN; the list already holds every
  // convention, so resolve the display name here rather than fetching it again.
  const successorName = useMemo(() => {
    const fqn = selectedDetail?.superseded_by_fqn
    if (!fqn) return undefined
    return conventions.find((c) => c.fqn === fqn)?.name
  }, [selectedDetail, conventions])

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
      const c = conventions.find((x) => x.fqn === fqn)
      setPendingDelete({
        fqn,
        name: c?.name ?? fqn,
        boundCount: c?.bound_count ?? 0,
      })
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
  }, [pendingDelete, deleteMutation, selectedFqn])

  const handleSelect = useCallback((fqn: string) => {
    setSelectedFqn(fqn)
    setEditing(false)
  }, [])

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
  }, [])

  const handleEdit = useCallback((fqn: string) => {
    setSelectedFqn(fqn)
    setEditing(true)
  }, [])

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

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-64">
        <LoadingSpinner />
      </div>
    )
  }

  const totalCount = data?.total ?? 0
  // The payload carries deletions the current view hides, so "is this list
  // narrowed?" has to be asked against the view's own population — otherwise the
  // header reads "59 of 59 conventions" the moment a single rule is deleted.
  const viewTotal = view === 'deleted' ? deletedCount : totalCount
  const showingFiltered = filtered.length !== viewTotal
  const hasDetail = selectedFqn !== null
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

  return (
    <div className="flex h-full flex-col overflow-hidden">
      {/* Fixed top zone — header + toolbar stay pinned while the list + detail
          region below scroll independently. */}
      <div className="shrink-0 space-y-4 px-6 pt-6 pb-4">
        {/* Header — on a phone the filter takes its own full-width line and the actions wrap
            under it; in one row they ran past the right edge, out of reach. */}
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3">
        <div className="flex items-center gap-2">
          <ScrollText className="h-5 w-5" />
          <h1 className="text-2xl font-bold">Conventions</h1>
        </div>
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
      </div>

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
              <Badge
                variant={severityFilter === 'all' ? 'default' : 'outline'}
                className="cursor-pointer text-xs"
                onClick={() => setSeverityFilter('all')}
              >
                All
              </Badge>
              {sevFacets.map(({ severity: sev, count }) => (
                <Badge
                  key={sev}
                  variant={severityFilter === sev ? 'default' : 'outline'}
                  className="cursor-pointer text-xs"
                  onClick={() =>
                    setSeverityFilter(severityFilter === sev ? 'all' : sev)
                  }
                >
                  {count} {sev}
                </Badge>
              ))}
              {/* Shown while the rulebook holds a draft, and while pressed even after the last
                  one is approved: an active filter never disappears from under its list. */}
              {(draftsInRulebook > 0 || draftsOnly) && (
                <Badge
                  role="button"
                  aria-pressed={draftsOnly}
                  variant="outline"
                  title="Rules you wrote in draft mode. Only you see them until you approve them."
                  className={cn(
                    'cursor-pointer text-xs',
                    draftsOnly
                      ? 'border-transparent bg-amber-500 text-amber-950 hover:bg-amber-500/90'
                      : 'border-amber-500/40 text-amber-600 dark:text-amber-400',
                  )}
                  onClick={() => setDraftsOnly(!draftsOnly)}
                >
                  {draftsInScope} {draftsInScope === 1 ? 'draft' : 'drafts'}
                </Badge>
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
      </div>

      {/* Content region — fills the remaining height. The list and the detail
          panel each own an independent scroll area, so opening a convention no
          longer scrolls the page (the old whole-page scroll forced a jump back
          to the top to read a selected entry). */}
      <div className="min-h-0 flex-1">
        {filtered.length === 0 ? (
          <div className="h-full overflow-y-auto px-6 py-6">
            <EmptyState
              icon={<ScrollText className="h-12 w-12" />}
              title={emptyCopy.title}
              description={emptyCopy.description}
              action={
                emptyCopy.clearLabel && (
                  <Button variant="outline" size="sm" onClick={clearFilters}>
                    {emptyCopy.clearLabel}
                  </Button>
                )
              }
            />
          </div>
        ) : hasDetail && !selectionMode ? (
          /* Master-detail: list (own scroll) + detail (own scroll). On narrow
             screens the list hides while a detail is open — the panel's ✕
             returns to the list. */
          <div className="flex h-full gap-4 overflow-hidden px-6 py-6">
            {/* `p-1` on the inner list insets the cards so a selected card's
                `ring-2` and the card shadow aren't clipped by the scroll
                container's overflow (the outer px-6/py-6 doesn't reach here). */}
            <div className="hidden min-h-0 shrink-0 overflow-y-auto lg:block lg:w-2/5 xl:w-[34%]">
              <div className="space-y-2 p-1 pr-3">
                {filtered.map((c) => (
                  <ConventionCard
                    key={c.fqn}
                    convention={c}
                    selected={c.fqn === selectedFqn}
                    compact
                    onSelect={handleSelect}
                    onEdit={handleEdit}
                    onDelete={handleDelete}
                    onApprove={handleApprove}
                  />
                ))}
              </div>
            </div>

            <div className="min-h-0 flex-1 overflow-hidden p-1">
              <ConventionDetailPanel
                detail={selectedDetail}
                isLoading={detailLoading}
                editing={editing}
                isSaving={updateMutation.isPending}
                onClose={() => {
                  setSelectedFqn(null)
                  setEditing(false)
                }}
                onStartEdit={() => setEditing(true)}
                onCancelEdit={() => setEditing(false)}
                onSave={handleSave}
                onRestore={
                  selectedDetail?.deleted_at
                    ? () => handleRestore(selectedDetail.fqn)
                    : undefined
                }
                successorName={successorName}
                onOpenSuccessor={handleSelect}
                onDelete={() => {
                  if (selectedFqn) handleDelete(selectedFqn)
                }}
              />
            </div>
          </div>
        ) : (
          /* Full-width list (own scroll) when no entry is selected. */
          <div className="h-full overflow-y-auto px-6 py-6">
            <div className="space-y-3">
              {filtered.map((c) => (
                <ConventionCard
                  key={c.fqn}
                  convention={c}
                  onSelect={handleSelect}
                  onEdit={handleEdit}
                  onDelete={handleDelete}
                  onApprove={handleApprove}
                  selectable={selectionMode}
                  checked={selectedForCopy.has(c.fqn)}
                  onToggleCheck={toggleCopy}
                />
              ))}
            </div>
          </div>
        )}
      </div>

      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null)
        }}
        title="Delete this convention?"
        description={
          pendingDelete && pendingDelete.boundCount > 0 ? (
            <>
              It will be unbound from{' '}
              <span className="font-medium text-foreground">
                {pendingDelete.boundCount}{' '}
                {pendingDelete.boundCount === 1 ? 'entity' : 'entities'}
              </span>{' '}
              and removed from the project.
            </>
          ) : (
            <>The convention will be permanently removed from the project.</>
          )
        }
        itemHint="Convention"
        itemName={pendingDelete?.name}
        confirmLabel="Delete convention"
        reversibilityNote="This cannot be undone."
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
    </div>
  )
}

export default ConventionsPage
