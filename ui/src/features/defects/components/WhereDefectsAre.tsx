import { useState } from 'react'
import { AlertTriangle } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { ComponentFacet } from '../lib/board'

/** How many components the strip shows before the rest go behind "Show all". */
const COMPACT = 8

/** The description a component outside the project's vocabulary carries (DF-7.3). */
export const FOREIGN_HINT =
  'not a component of this project — neither an architecture group nor a top directory; a misspelt name is corrected by giving the defect its right component'

interface StripProps {
  facets: ComponentFacet[]
  /** Components outside the project's vocabulary. */
  foreign: ReadonlySet<string>
  /** The component filter: pressing a component sets it, pressing it again clears it. */
  component: string
  onComponent: (c: string) => void
}

/**
 * Where the open defects are (DF-8.3): every component the register names, most open defects first, each with a
 * rule as long as its share of the largest — the whole before its parts. Pressing one narrows the list to it.
 * A component that is not the project's own is marked, and says why on hover. Past eight components the strip
 * shows the busiest, the chosen one and the foreign ones; "Show all" brings the rest, zeros included.
 */
export function WhereDefectsAre({ facets, foreign, component, onComponent }: Readonly<StripProps>) {
  const [all, setAll] = useState(false)
  const most = Math.max(1, ...facets.map((f) => f.count))
  const shown = all || facets.length <= COMPACT ? facets : compact(facets, foreign, component)
  const hidden = facets.length - shown.length
  return (
    <div
      role="group"
      aria-label="Where open defects are"
      className="-mx-1 flex gap-1.5 overflow-x-auto px-1 pb-1 sm:flex-wrap sm:overflow-visible"
    >
      {shown.map((f) => (
        <ComponentChip
          key={f.component}
          facet={f}
          share={f.count / most}
          foreign={foreign.has(f.component)}
          active={component === f.component}
          onPress={onComponent}
        />
      ))}
      {(hidden > 0 || all) && facets.length > COMPACT && <ShowAll all={all} total={facets.length} onToggle={() => setAll(!all)} />}
    </div>
  )
}

function ShowAll({ all, total, onToggle }: Readonly<{ all: boolean; total: number; onToggle: () => void }>) {
  return (
    <button
      type="button"
      onClick={onToggle}
      className="shrink-0 rounded-md px-2 py-1.5 text-sm text-muted-foreground underline-offset-2 hover:text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      {all ? 'Show fewer' : `Show all ${total}`}
    </button>
  )
}

/** The busiest components, then the chosen and the foreign ones the cut left out — in the strip's own order. */
function compact(facets: ComponentFacet[], foreign: ReadonlySet<string>, component: string): ComponentFacet[] {
  const keep = new Set(facets.slice(0, COMPACT).map((f) => f.component))
  return facets.filter((f) => keep.has(f.component) || f.component === component || foreign.has(f.component))
}

interface ChipProps {
  facet: ComponentFacet
  /** The count as a share of the largest, 0..1. */
  share: number
  foreign: boolean
  active: boolean
  onPress: (c: string) => void
}

function ComponentChip({ facet, share, foreign, active, onPress }: Readonly<ChipProps>) {
  return (
    <button
      type="button"
      aria-pressed={active}
      title={foreign ? `${facet.component}: ${FOREIGN_HINT}` : undefined}
      onClick={() => onPress(active ? '' : facet.component)}
      className={cn(
        'relative flex shrink-0 items-baseline gap-2 overflow-hidden rounded-md border px-2.5 pt-1 pb-1.5 text-sm transition-colors',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        active ? 'border-foreground/40 bg-muted' : 'bg-card/40 hover:bg-muted/50',
        foreign && 'border-dashed border-amber-500/70',
        facet.count === 0 && !active && 'text-muted-foreground',
      )}
    >
      {foreign && <AlertTriangle aria-hidden className="h-3.5 w-3.5 shrink-0 self-center text-amber-600 dark:text-amber-400" />}
      <span className="max-w-[12rem] truncate">{facet.component}</span>
      <span className="font-semibold tabular-nums">{facet.count}</span>
      <span
        aria-hidden
        className={cn('absolute bottom-0 left-0 h-0.5', foreign ? 'bg-amber-500/70' : 'bg-foreground/35')}
        style={{ width: `${share * 100}%` }}
      />
    </button>
  )
}
