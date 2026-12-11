import { useMemo } from 'react'
import { Flag } from 'lucide-react'
import { DebouncedSearchBox } from '@/components/common/DebouncedSearchBox'
import { ShowMoreRows } from '@/components/common/ShowMoreRows'
import { useIncrementalReveal } from '@/lib/use-incremental-reveal'
import { cn } from '@/lib/utils'
import { SORTS, SORT_LABEL, TABS, TAB_LABEL, type StatusTab } from '../lib/board'
import type { DefectRow } from '../lib/defect-register'
import type { FixCommit } from '../lib/fix-commits'
import type { BoardView } from '../lib/use-board-filter'
import { DefectCard } from './DefectCard'

interface ListProps {
  projectId: string
  view: BoardView
  tabs: Record<StatusTab, number>
  rows: DefectRow[]
  triageCount: number
  /** Each open defect a commit says it fixes → those commits (DF-7.5). */
  fixes: ReadonlyMap<string, FixCommit[]>
  /** The defect open in the panel, marked in the list. */
  selectedId: string | undefined
  /** From `sm` the triage toggle and the order stand here; below it, behind "Filters" above the tabs. */
  wide: boolean
}

/**
 * The register as a list for triage (DF-8.1): one tab per status, the chosen tab's rows across the whole width
 * in the chosen order. "Without a status" appears only when there is such an entry, and in amber: those entries
 * are in no count until someone gives them a status.
 */
export function DefectList({ projectId, view, tabs, rows, triageCount, fixes, selectedId, wide }: Readonly<ListProps>) {
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end justify-between gap-x-4 gap-y-2 border-b">
        <StatusTabs view={view} tabs={tabs} />
        <ListTools view={view} triageCount={triageCount} wide={wide} />
      </div>
      <section aria-label={TAB_LABEL[view.tab]} className="min-w-0 rounded-lg border">
        {rows.length === 0 ? (
          <p className="px-4 py-8 text-center text-sm text-muted-foreground">{emptyTab(view.tab)}</p>
        ) : (
          <Rows
            projectId={projectId}
            rows={rows}
            fixes={fixes}
            selectedId={selectedId}
            resetKey={`${view.tab}|${view.sort}|${view.severity}|${view.component}|${view.triage}|${view.q}|${view.branch}`}
          />
        )}
      </section>
    </div>
  )
}

function emptyTab(tab: StatusTab): string {
  if (tab === 'in-progress') return 'Nobody has taken a defect into work. Open defects move here with Status → In progress.'
  if (tab === 'closed') return 'No defect is closed on this line yet.'
  return 'No open defect on this line passes these filters.'
}

function StatusTabs({ view, tabs }: Readonly<{ view: BoardView; tabs: Record<StatusTab, number> }>) {
  const shown = TABS.filter((t) => t !== 'none' || tabs.none > 0 || view.tab === 'none')
  return (
    <div role="tablist" aria-label="Defects by status" className="-mb-px flex gap-1 overflow-x-auto">
      {shown.map((t) => {
        const selected = view.tab === t
        const warn = t === 'none'
        return (
          <button
            key={t}
            type="button"
            role="tab"
            aria-selected={selected}
            onClick={() => view.set('tab', t === 'open' ? '' : t)}
            className={cn(
              'flex shrink-0 items-baseline gap-1.5 border-b-2 px-3 py-2 text-sm transition-colors',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
              selected ? 'border-foreground font-medium text-foreground' : 'border-transparent text-muted-foreground hover:text-foreground',
              warn && 'text-amber-700 dark:text-amber-400',
            )}
          >
            {TAB_LABEL[t]}
            <span className="tabular-nums">{tabs[t]}</span>
          </button>
        )
      })}
    </div>
  )
}

/** The component filter is the strip of where defects are, above the list; here — triage, order and search. */
function ListTools({ view, triageCount, wide }: Readonly<{ view: BoardView; triageCount: number; wide: boolean }>) {
  return (
    <div className="flex w-full min-w-0 flex-wrap items-center gap-2 pb-2 text-sm sm:w-auto">
      {wide && <TriageToggle view={view} count={triageCount} />}
      {wide && <OrderSelect view={view} />}
      <DebouncedSearchBox
        query={view.q}
        onCommit={(q) => view.set('q', q)}
        placeholder="Search titles"
        label="Search defect titles"
        className="w-full sm:w-56"
      />
    </div>
  )
}

export function TriageToggle({ view, count }: Readonly<{ view: BoardView; count: number }>) {
  return (
    <button
      type="button"
      aria-pressed={view.triage}
      onClick={() => view.set('triage', view.triage ? '' : '1')}
      className={cn(
        'flex h-8 items-center gap-1.5 rounded-md border px-2.5 transition-colors',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        view.triage ? 'border-amber-500/60 bg-amber-500/10 text-foreground' : 'text-muted-foreground hover:bg-muted/50',
      )}
    >
      <Flag className="h-3.5 w-3.5 shrink-0" />
      Needs triage
      <span className="font-medium tabular-nums text-foreground">{count}</span>
    </button>
  )
}

export function OrderSelect({ view }: Readonly<{ view: BoardView }>) {
  return (
    <select
      aria-label="Order"
      value={view.sort}
      onChange={(e) => view.set('sort', e.target.value)}
      className="h-8 rounded-md border bg-background px-2 text-sm"
    >
      {SORTS.map((s) => (
        <option key={s} value={s}>
          {SORT_LABEL[s]}
        </option>
      ))}
    </select>
  )
}

interface RowsProps {
  projectId: string
  rows: DefectRow[]
  fixes: ReadonlyMap<string, FixCommit[]>
  selectedId: string | undefined
  resetKey: string
}

function Rows({ projectId, rows, fixes, selectedId, resetKey }: Readonly<RowsProps>) {
  const today = useMemo(() => new Date(), [])
  const reveal = useIncrementalReveal(rows.length, resetKey)
  return (
    <>
      <ul>
        {rows.slice(0, reveal.limit).map((row) => (
          <DefectCard key={row.fqn} projectId={projectId} row={row} today={today} fixes={fixes.get(row.id)} selected={row.id === selectedId} />
        ))}
      </ul>
      <div className="pb-2">
        <ShowMoreRows
          shown={Math.min(reveal.limit, rows.length)}
          total={rows.length}
          hidden={reveal.hidden}
          onShowMore={reveal.showMore}
        />
      </div>
    </>
  )
}
