import { cn } from '@/lib/utils'
import { severityAccent, type SeverityAccent } from '../lib/source-display'
import type { SeverityFacet } from '../lib/severity-filter'

interface SeveritySummaryProps {
  /** Count across every severity in scope — the "All" tile, and the way back. */
  total: number
  /** One tile per severity present, worst first (see `severityFacets`). */
  facets: SeverityFacet[]
  /** Selected severities; empty means no filter and lights up "All". */
  selected: string[]
  onToggle: (severity: string) => void
  onClear: () => void
}

interface Tile {
  key: string
  label: string
  count: number
  accent: SeverityAccent | null
  active: boolean
  onClick: () => void
}

const NEUTRAL_SELECTED = 'border-foreground/25 bg-muted/60'

/**
 * Severity stat tiles that double as the severity filter — clicking a tile
 * narrows the list to that severity, clicking more adds them, "All" clears.
 *
 * The tiles were already the distribution readout, so filtering by direct
 * manipulation needs no second control; selection is drawn in the severity's own
 * color so the page keeps speaking one color language. Shared by the unified and
 * the native-only issue views, which keeps the URL behaviour identical in both.
 */
export function SeveritySummary({
  total,
  facets,
  selected,
  onToggle,
  onClear,
}: Readonly<SeveritySummaryProps>) {
  const tiles: Tile[] = [
    {
      key: '__all__',
      label: 'All',
      count: total,
      accent: null,
      active: selected.length === 0,
      onClick: onClear,
    },
    ...facets.map((facet) => ({
      key: facet.severity,
      label: facet.severity,
      count: facet.count,
      accent: severityAccent(facet.severity),
      active: selected.includes(facet.severity),
      onClick: () => onToggle(facet.severity),
    })),
  ]

  return (
    <div className="flex flex-wrap gap-2">
      {tiles.map((tile) => (
        <button
          key={tile.key}
          type="button"
          aria-pressed={tile.active}
          aria-label={
            tile.key === '__all__'
              ? `All severities (${tile.count})`
              : `${tile.label} (${tile.count})`
          }
          onClick={tile.onClick}
          className={cn(
            'flex min-w-[96px] flex-1 items-center gap-2.5 rounded-lg border px-3 py-2.5 text-left',
            'transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
            // Exactly one background class per state: `bg-card/40` and the
            // selected tint are same-specificity utilities, so letting both
            // through would leave the winner to stylesheet order.
            tile.active
              ? (tile.accent?.selected ?? NEUTRAL_SELECTED)
              : 'bg-card/40 hover:bg-muted/50',
          )}
        >
          <span
            className={cn('h-2.5 w-2.5 shrink-0 rounded-full', tile.accent?.dot ?? 'bg-foreground/40')}
          />
          <div className="flex flex-col">
            <span
              className={cn(
                'text-2xl font-semibold leading-none tabular-nums',
                tile.accent?.text ?? 'text-foreground',
              )}
            >
              {tile.count}
            </span>
            <span className="mt-1 text-[10px] font-medium uppercase tracking-wider text-muted-foreground">
              {tile.label}
            </span>
          </div>
        </button>
      ))}
    </div>
  )
}
