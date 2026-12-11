import { cn } from '@/lib/utils'

interface FilterChipProps {
  active: boolean
  label: string
  count: number
  onClick: () => void
}

/**
 * One pill in a Quality filter row — source, category or smell type. Shared so
 * every filter row on the page reads and behaves the same; severity is the one
 * exception, filtered from the stat tiles themselves (see `SeveritySummary`).
 */
export function FilterChip({ active, label, count, onClick }: Readonly<FilterChipProps>) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cn(
        'rounded-full px-3 py-1 text-xs font-medium transition-colors',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        active
          ? 'bg-primary text-primary-foreground'
          : 'bg-muted text-muted-foreground hover:bg-muted/80',
      )}
    >
      {label} ({count})
    </button>
  )
}
