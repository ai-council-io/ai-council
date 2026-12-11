import { cn } from '@/lib/utils'
import { useToolUsage } from '../api/use-tool-usage'
import { groupCalls, visibleGroups, type RunGroup } from '../lib/run-kinds'

interface RunKindFilterProps {
  selected: RunGroup
  onSelect: (group: RunGroup) => void
}

/**
 * Who ran the calls the panels below count — people, background jobs, the release gate.
 *
 * Each chip's number is that group's calls in the window, read from the server's per-kind counts,
 * which are NOT narrowed by the selection: picking "Background jobs" leaves "With people" showing
 * its own number rather than zero, so the row can be compared at a glance (base/scope facets).
 * The selected chip stays even when its group holds nothing — a filter that hides itself leaves
 * an empty panel with no way back.
 */
export function RunKindFilter({ selected, onSelect }: RunKindFilterProps) {
  const { data } = useToolUsage(selected.kinds)
  const counts = data?.run_kind_counts ?? []
  const groups = visibleGroups(counts, selected.key)

  return (
    <div className="space-y-1.5" data-testid="run-kind-filter">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h3 className="text-sm font-medium">Who ran these calls</h3>
        <p className="text-xs text-muted-foreground">
          Filters Tool adoption and Answer quality below
        </p>
      </div>
      <div role="group" aria-label="Who ran the calls" className="flex flex-wrap gap-1.5">
        {groups.map((group) => (
          <RunKindChip
            key={group.key}
            group={group}
            active={group.key === selected.key}
            calls={data ? groupCalls(counts, group) : null}
            onSelect={onSelect}
          />
        ))}
      </div>
    </div>
  )
}

/** One group of runs: its label, and its own number of calls in the window (… until known). */
function RunKindChip(props: {
  group: RunGroup
  active: boolean
  calls: number | null
  onSelect: (group: RunGroup) => void
}) {
  const { group, active, calls, onSelect } = props
  return (
    <button
      type="button"
      aria-pressed={active}
      title={group.title}
      data-testid={`run-kind-${group.key}`}
      onClick={() => onSelect(group)}
      className={cn(
        'rounded-full px-3 py-1 text-xs font-medium transition-colors',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        active ? 'bg-primary text-primary-foreground' : 'bg-muted text-muted-foreground hover:bg-muted/80',
      )}
    >
      {group.label}
      <span className="ml-1.5 tabular-nums opacity-75">{calls === null ? '…' : calls.toLocaleString()}</span>
    </button>
  )
}
