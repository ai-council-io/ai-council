import { useId, useState, type ReactNode, type Ref } from 'react'
import {
  ArrowUpDown,
  BookOpen,
  CheckSquare,
  Copy,
  Eye,
  EyeOff,
  FlaskConical,
  GitBranch,
  ShieldCheck,
  SlidersHorizontal,
} from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { DebouncedSearchBox } from '@/components/common/DebouncedSearchBox'
import { WorkPageHeader } from '@/components/common/WorkPage'
import { BranchPicker } from '@/features/branches/components/BranchPicker'
import { cn } from '@/lib/utils'
import type { SendResult } from '@/lib/send-result'
import type { KnowledgeCreateInput, KnowledgeListResponse } from '@/types/api'
import { listingBranch, narrowingCount, SORT_OPTIONS, type KnowledgeFilters } from '../lib/use-knowledge-filters'
import type { SearchNote } from '../lib/search-explanation'
import { BranchScopeNotice } from './BranchScopeNotice'
import { CreateKnowledgeDialog } from './CreateKnowledgeDialog'
import { MyDraftsToggle } from './MyDraftsToggle'
import { RequirementCoveragePanel } from './RequirementCoveragePanel'
import { SearchNotice } from './SearchNotice'
import { SeedPanel } from './SeedPanel'

const EMPTY_COUNTS: Record<string, number> = {}

export interface KnowledgeHeaderProps {
  detailOpen: boolean
  focusRef: Ref<HTMLHeadingElement>
  wide: boolean
  mostRead: ReactNode
  projectId: string | undefined
  filters: KnowledgeFilters
  /** The listing's first page: counts, facets and the branch scope it was read in. */
  first: KnowledgeListResponse | undefined
  isRefreshing: boolean
  query: string
  onCommitQuery: (query: string) => void
  searchNotes: SearchNote[]
  myDraftCount: number | undefined
  actions: HeaderActions
  /** The copy-to-project bar, drawn by the page while selecting. */
  selectionBar: ReactNode
}

export interface HeaderActions {
  canEdit: boolean
  selecting: boolean
  onToggleSelect: () => void
  checking: boolean
  onCheckDiagrams: () => void
  creating: boolean
  onCreate: (input: KnowledgeCreateInput) => Promise<SendResult>
}

export function KnowledgeHeader(props: Readonly<KnowledgeHeaderProps>) {
  const { wide } = props
  const [open, setOpen] = useState(false)
  const blockId = useId()
  const toggle = (
    <FiltersToggle open={open} onToggle={() => setOpen((o) => !o)} controls={blockId} count={narrowingCount(props.filters, !wide)} />
  )
  return (
    <WorkPageHeader
      title="Knowledge"
      icon={<BookOpen aria-hidden="true" className="h-5 w-5 shrink-0" />}
      summary={<EntryCount {...props} />}
      tools={<HeaderTools actions={props.actions} wide={wide} />}
      testId="knowledge-header"
      detailOpen={props.detailOpen}
      focusRef={props.focusRef}
    >
      <div className="flex flex-wrap items-center gap-2">
        <ListingTools {...props} filtersToggle={toggle} />
        <RequirementCoveragePanel projectId={props.projectId ?? ''} branch={listingBranch(props.filters)} />
      </div>
      <ListingNotices {...props} />
      {props.selectionBar}
      <FiltersBlock {...props} id={blockId} open={open} wide={wide} />
    </WorkPageHeader>
  )
}

type Placed = Readonly<KnowledgeHeaderProps>

function ListingNotices(props: Placed) {
  return (
    <>
      <BranchScopeNotice
        branch={listingBranch(props.filters)}
        scope={props.isRefreshing ? undefined : props.first?.out_of_scope}
        cutoffUnknown={props.first?.cutoff_unknown}
        onPick={props.filters.setBranch}
      />
      <SearchNotice notes={props.searchNotes} onPickTag={props.onCommitQuery} />
    </>
  )
}

function HeaderTools({ actions, wide }: Pick<Placed, 'actions' | 'wide'>) {
  return (
    <div className="flex min-w-0 flex-wrap items-center justify-end gap-2">
      {wide && <PageTools actions={actions} />}
      {actions.canEdit && <CreateKnowledgeDialog onSubmit={actions.onCreate} isPending={actions.creating} />}
    </div>
  )
}

function ListingTools(props: Placed & { filtersToggle: ReactNode }) {
  return (
    <>
      <DebouncedSearchBox query={props.query} onCommit={props.onCommitQuery}
        placeholder="Search titles or tags..." className="min-w-32 flex-1" />
      {props.wide && <BranchChoice {...props} />}
      {props.wide && <SortMenu filters={props.filters} />}
      {props.filtersToggle}
    </>
  )
}
function FiltersToggle({ open, onToggle, controls, count }: {
  open: boolean
  onToggle: () => void
  controls: string
  count: number
}) {
  return (
    <Button
      type="button"
      variant={open ? 'secondary' : 'outline'}
      size="sm"
      className="shrink-0 gap-1.5"
      aria-expanded={open}
      aria-controls={controls}
      onClick={onToggle}
    >
      <SlidersHorizontal className="h-3.5 w-3.5" />
      Filters
      {count > 0 && (
        <Badge variant="secondary" className="h-5 min-w-5 justify-center px-1 text-xs tabular-nums">
          {count}
          <span className="sr-only"> active</span>
        </Badge>
      )}
    </Button>
  )
}

function BranchChoice({ projectId, filters }: Placed) {
  if (filters.showMyDrafts) {
    return (
      <span
        className="flex items-center gap-1.5 text-xs text-muted-foreground"
        title="Your drafts are listed from every branch; each card names its branch"
      >
        <GitBranch className="h-3.5 w-3.5 shrink-0" />
        All branches
      </span>
    )
  }
  return (
    <BranchPicker projectId={projectId} value={filters.branch} onChange={filters.setBranch} purpose="Read knowledge as seen from" />
  )
}

function PageTools({ actions }: { actions: HeaderActions }) {
  return (
    <>
      <Button variant={actions.selecting ? 'secondary' : 'outline'} size="sm" onClick={actions.onToggleSelect} className="gap-1">
        <CheckSquare className="h-3.5 w-3.5" />
        {actions.selecting ? 'Cancel' : 'Select'}
      </Button>
      {actions.canEdit && <Button variant="outline" size="sm" onClick={actions.onCheckDiagrams} disabled={actions.checking} className="gap-1">
        <ShieldCheck className="h-3.5 w-3.5" />
        {actions.checking ? 'Checking...' : 'Check diagrams'}
      </Button>}
    </>
  )
}

function EntryCount(props: Placed) {
  const total = props.first?.total ?? 0
  const base = props.first?.base_total ?? total
  if (base <= 0) return null
  const filtered = Boolean(props.query || props.filters.typeFilter)
  return (
    <span className="text-xs text-muted-foreground" data-testid="knowledge-entry-count">
      {filtered ? `${total} of ${base} entries` : `${base} entries`}
    </span>
  )
}

function SortMenu({ filters }: { filters: KnowledgeFilters }) {
  const label = SORT_OPTIONS.find((o) => o.value === filters.sortField)?.label
  const arrow = (dir: string) => (dir === 'asc' ? '↑' : '↓')
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size="sm" className="h-7 gap-1 text-xs">
          <ArrowUpDown className="h-3 w-3" />
          {label} {arrow(filters.sortDirection)}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        <DropdownMenuLabel>Sort by</DropdownMenuLabel>
        <DropdownMenuSeparator />
        {SORT_OPTIONS.map((opt) => (
          <DropdownMenuItem key={opt.value} onClick={() => filters.chooseSort(opt.value)}>
            {opt.label}
            {filters.sortField === opt.value && <span className="ml-auto text-xs">{arrow(filters.sortDirection)}</span>}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** Every type the base holds, with the count the search leaves — zero included (base/scope by the server). */
function TypeFilters({ filters, byType }: { filters: KnowledgeFilters; byType: Record<string, number> }) {
  return (
    <div role="group" aria-label="Entry type" className="flex flex-wrap items-center gap-1.5">
      <TypeFilter active={filters.typeFilter === null} onClick={() => filters.setTypeFilter(null)}>All</TypeFilter>
      {Object.entries(byType).map(([type, count]) => (
        <TypeFilter key={type} active={filters.typeFilter === type}
          onClick={() => filters.setTypeFilter(filters.typeFilter === type ? null : type)}>
          {count} {type}
        </TypeFilter>
      ))}
    </div>
  )
}

function TypeFilter({ active, onClick, children }: { active: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <Button size="sm" variant={active ? 'secondary' : 'outline'} className="h-7 px-2 text-xs"
      aria-pressed={active} onClick={onClick}>
      {children}
    </Button>
  )
}

function ViewToggles({ filters, first, myDraftCount }: Placed) {
  const base = first?.base_total ?? first?.total ?? 0
  return (
    <div role="group" aria-label="Entry visibility" className="flex flex-wrap items-center gap-1">
      {base > 0 && <MyDraftsToggle count={myDraftCount} active={filters.showMyDrafts} onToggle={filters.toggleMyDrafts} />}
      <Button variant={filters.showDrafts ? 'secondary' : 'ghost'} size="sm" className="h-7 gap-1 text-xs" onClick={filters.toggleDrafts}>
        <FlaskConical className="h-3 w-3" />
        {filters.showDrafts ? 'Hide unreviewed' : 'Show unreviewed'}
      </Button>
      <Button
        variant={filters.showUnmeasured ? 'secondary' : 'ghost'}
        size="sm"
        className="h-7 gap-1 text-xs"
        aria-pressed={filters.showUnmeasured}
        title="Entries whose writer's branch was not measured, and entries held until their branch is established"
        onClick={filters.toggleUnmeasured}
      >
        <GitBranch className="h-3 w-3" />
        Branch not measured
      </Button>
      <Button variant="ghost" size="sm" className="h-7 gap-1 text-xs" onClick={filters.toggleDeleted}>
        {filters.showDeleted ? <EyeOff className="h-3 w-3" /> : <Eye className="h-3 w-3" />}
        {filters.showDeleted ? 'Hide deleted' : 'Show deleted'}
      </Button>
    </div>
  )
}

function FiltersBlock(props: Placed & { id: string; open: boolean }) {
  return (
    <div
      id={props.id}
      data-testid="knowledge-filters"
      className={cn(
        props.open ? 'flex' : 'hidden',
        'flex-col gap-2 rounded-md border bg-muted/30 p-2.5',
      )}
    >
      {!props.wide && <PhoneFilterControls {...props} />}
      <TypeFilters filters={props.filters} byType={props.first?.by_type ?? EMPTY_COUNTS} />
      <ViewToggles {...props} />
      {props.mostRead}
      {/* Only while reviewing drafts: the panel's subject IS the drafts. */}
      {props.filters.showDrafts && <SeedPanel projectId={props.projectId} canEdit={props.actions.canEdit} />}
    </div>
  )
}

function PhoneFilterControls(props: Placed) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <BranchChoice {...props} />
      <SortMenu filters={props.filters} />
      <PageTools actions={props.actions} />
    </div>
  )
}

/** The copy-to-project bar while selecting: "all" names what it selects — the loaded rows. */
export function SelectionBar({ count, selectAllLabel, onSelectAll, onClear, onCopy }: {
  count: number
  selectAllLabel: string
  onSelectAll: () => void
  onClear: () => void
  onCopy: () => void
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-md border bg-muted/40 px-3 py-2 text-sm">
      <span className="text-muted-foreground">{count} selected</span>
      <Button variant="ghost" size="sm" className="h-7 text-xs" onClick={onSelectAll}>
        {selectAllLabel}
      </Button>
      <Button variant="ghost" size="sm" className="h-7 text-xs" onClick={onClear} disabled={count === 0}>
        Clear
      </Button>
      <Button size="sm" className="ml-auto h-7 gap-1 text-xs" onClick={onCopy} disabled={count === 0}>
        <Copy className="h-3.5 w-3.5" />
        Copy to project…
      </Button>
    </div>
  )
}
