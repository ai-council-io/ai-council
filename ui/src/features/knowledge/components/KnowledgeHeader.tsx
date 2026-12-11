import { useId, useState, type ReactNode } from 'react'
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
import { BranchPicker } from '@/features/branches/components/BranchPicker'
import { MostReadKnowledgePanel } from '@/features/telemetry/components/MostReadKnowledgePanel'
import { useMediaQuery } from '@/lib/use-media-query'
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

/** Tailwind's `lg`, which is also where the page puts the list beside an open entry. */
const WIDE = '(min-width: 64rem)'
const EMPTY_COUNTS: Record<string, number> = {}

export interface KnowledgeHeaderProps {
  /** Where the header stands while an entry is open (`paneClasses` of the page). */
  className: string
  projectId: string | undefined
  filters: KnowledgeFilters
  /** The listing's first page: counts, facets and the branch scope it was read in. */
  first: KnowledgeListResponse | undefined
  query: string
  onCommitQuery: (query: string) => void
  searchNotes: SearchNote[]
  myDraftCount: number | undefined
  actions: HeaderActions
  /** The copy-to-project bar, drawn by the page while selecting. */
  selectionBar: ReactNode
}

export interface HeaderActions {
  selecting: boolean
  onToggleSelect: () => void
  checking: boolean
  onCheckDiagrams: () => void
  creating: boolean
  onCreate: (input: KnowledgeCreateInput) => Promise<SendResult>
}

/**
 * The Knowledge page's pinned header (KR-48).
 *
 * What it does not do: it does not move the search box or Create between breakpoints — CSS lays them
 * out — and it never unmounts Most-read, Requirements or Seed: folding the filters hides them by
 * class. What DOES move is the six controls that carry no state of their own (branch, Select, Check
 * diagrams, sort, types, view toggles): from `lg` they stand in the title row and the toolbar as
 * they always have; below it, in the one block behind "Filters". One element cannot stand in two
 * parents, and drawing them twice was rejected, so the width is read in JS (`useMediaQuery`) for
 * them alone. Where `matchMedia` is missing (jsdom) the desktop layout is drawn.
 */
export function KnowledgeHeader(props: Readonly<KnowledgeHeaderProps>) {
  const wide = useMediaQuery(WIDE, true)
  const [open, setOpen] = useState(false)
  const blockId = useId()
  const toggle = (
    <FiltersToggle open={open} onToggle={() => setOpen((o) => !o)} controls={blockId} count={narrowingCount(props.filters)} />
  )
  return (
    <div
      className={cn('flex shrink-0 flex-col gap-3 px-4 pt-4 pb-3 lg:gap-4 lg:px-6 lg:pt-6 lg:pb-4', props.className)}
      data-testid="knowledge-header"
    >
      <TitleRow {...props} wide={wide} filtersToggle={toggle} />
      {/* Adjacent to the count it qualifies: an empty page is a fact about the view, not the project. */}
      <BranchScopeNotice
        scope={props.first?.out_of_scope}
        cutoffUnknown={props.first?.cutoff_unknown}
        onPick={props.filters.setBranch}
      />
      <SearchNotice notes={props.searchNotes} onPickTag={props.onCommitQuery} />
      <Toolbar {...props} wide={wide} />
      {props.selectionBar}
      <FiltersBlock {...props} id={blockId} open={open} wide={wide} />
    </div>
  )
}

type Placed = Readonly<KnowledgeHeaderProps> & { wide: boolean }

/**
 * "Knowledge" and the page's actions. The group WRAPS and its children may shrink: an unbounded
 * child once drew "Create" off a 1600 px window (2026-09-07). Below `lg` the group dissolves into the
 * row, so Create shares the title's line and the search box takes the next one with "Filters".
 */
function TitleRow(props: Placed & { filtersToggle: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2">
        <BookOpen className="h-5 w-5" />
        <h1 className="text-2xl font-bold">Knowledge</h1>
      </div>
      <div className="flex min-w-0 flex-wrap items-center justify-end gap-2 max-lg:contents">
        {props.wide && <BranchChoice {...props} />}
        <div className="flex w-full items-center gap-2 max-lg:order-last lg:contents">
          <DebouncedSearchBox
            query={props.query}
            onCommit={props.onCommitQuery}
            placeholder="Search titles or tags..."
            className="max-lg:min-w-0 max-lg:flex-1 lg:w-52"
          />
          {props.filtersToggle}
        </div>
        {props.wide && <PageTools actions={props.actions} />}
        <CreateKnowledgeDialog onSubmit={props.actions.onCreate} isPending={props.actions.creating} />
      </div>
    </div>
  )
}

/** Below `lg` only: opens the block of filters, and says how many of them narrow the list. */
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
      className="shrink-0 gap-1.5 lg:hidden"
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
      <Button variant="outline" size="sm" onClick={actions.onCheckDiagrams} disabled={actions.checking} className="gap-1">
        <ShieldCheck className="h-3.5 w-3.5" />
        {actions.checking ? 'Checking...' : 'Check diagrams'}
      </Button>
    </>
  )
}

/** The count — always on the screen — and, from `lg`, the listing's controls beside it. */
function Toolbar(props: Placed) {
  const total = props.first?.total ?? 0
  const base = props.first?.base_total ?? total
  if (base <= 0) return null
  const filtered = Boolean(props.query || props.filters.typeFilter)
  return (
    <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
      <span data-testid="knowledge-entry-count">{filtered ? `${total} of ${base} entries` : `${base} entries`}</span>
      {props.wide && <ListControls {...props} />}
    </div>
  )
}

function ListControls(props: Placed) {
  return (
    <>
      <SortMenu filters={props.filters} />
      <TypeBadges filters={props.filters} byType={props.first?.by_type ?? EMPTY_COUNTS} />
      <ViewToggles filters={props.filters} myDraftCount={props.myDraftCount} />
    </>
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
function TypeBadges({ filters, byType }: { filters: KnowledgeFilters; byType: Record<string, number> }) {
  const pick = (type: string | null) => filters.setTypeFilter(filters.typeFilter === type ? null : type)
  return (
    <>
      <Badge variant={filters.typeFilter === null ? 'default' : 'outline'} className="cursor-pointer text-xs" onClick={() => filters.setTypeFilter(null)}>
        All
      </Badge>
      {Object.entries(byType).map(([type, count]) => (
        <Badge key={type} variant={filters.typeFilter === type ? 'default' : 'outline'} className="cursor-pointer text-xs" onClick={() => pick(type)}>
          {count} {type}
        </Badge>
      ))}
    </>
  )
}

function ViewToggles({ filters, myDraftCount }: { filters: KnowledgeFilters; myDraftCount: number | undefined }) {
  return (
    <div className="ml-auto flex flex-wrap items-center gap-1">
      {/* The viewer's own drafts, from every branch. Silent until there are some. */}
      <MyDraftsToggle count={myDraftCount} active={filters.showMyDrafts} onToggle={filters.toggleMyDrafts} />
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

/**
 * Behind "Filters" below `lg`: folded by default, bounded to the screen and scrolled on its own, so
 * the pinned part, the block and the list's margins fit 375×667 (KR-48). From `lg` it is no box at
 * all (`contents`): its panels stand in the header as they always have. The panels keep one DOM
 * place at every width, so folding never re-reads them or loses what a person expanded in them.
 */
function FiltersBlock(props: Placed & { id: string; open: boolean }) {
  return (
    <div
      id={props.id}
      data-testid="knowledge-filters"
      className={cn(
        props.open ? 'flex' : 'hidden',
        'max-h-[40dvh] flex-col gap-3 overflow-y-auto rounded-md border bg-muted/30 p-3 lg:contents',
      )}
    >
      {!props.wide && <PhoneFilterControls {...props} />}
      {/* Which entries agents actually read (AM-2.3): project-scoped, so it lives here. */}
      <MostReadKnowledgePanel projectId={props.projectId ?? ''} branch={listingBranch(props.filters)} />
      {/* Which requirements no test covers (KC-2.13). From lg the pinned zone bounds it; on a
          phone the block scrolls instead, and a second window inside it would trap the scroll. */}
      <div className="shrink-0 lg:max-h-[40vh] lg:overflow-y-auto">
        <RequirementCoveragePanel projectId={props.projectId ?? ''} branch={listingBranch(props.filters)} />
      </div>
      {/* Only while reviewing drafts: the panel's subject IS the drafts. */}
      {props.filters.showDrafts && <SeedPanel projectId={props.projectId} />}
    </div>
  )
}

function PhoneFilterControls(props: Placed) {
  const base = props.first?.base_total ?? props.first?.total ?? 0
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <BranchChoice {...props} />
        <PageTools actions={props.actions} />
      </div>
      {base > 0 && (
        <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
          <ListControls {...props} />
        </div>
      )}
    </>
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
    <div className="flex items-center gap-2 rounded-md border bg-muted/40 px-3 py-2 text-sm">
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
