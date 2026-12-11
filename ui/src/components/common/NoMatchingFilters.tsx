import { FilterX } from 'lucide-react'
import { Button } from '@/components/ui/button'

/**
 * What a filtered list shows when it HAS rows but the active filters exclude every one of them.
 * An empty area there reads as "nothing here" — the opposite of the truth — so it says the
 * filters did it and offers the way out. One component for every filtered list in the app
 * (Quality's issues, the review page's changes), so the way out reads the same everywhere.
 *
 * `what` is the plural noun the list holds; the test id is derived from it
 * (`no-matching-issues`, `no-matching-changes`).
 */
export function NoMatchingFilters({
  what,
  onClear,
}: Readonly<{ what: string; onClear: () => void }>) {
  return (
    <div
      className="flex flex-col items-center gap-3 rounded-lg border border-dashed py-10 text-center"
      data-testid={`no-matching-${what}`}
    >
      <p className="text-sm text-muted-foreground">No {what} match these filters.</p>
      <Button variant="outline" size="sm" onClick={onClear}>
        <FilterX className="mr-1.5 h-3.5 w-3.5" />
        Clear filters
      </Button>
    </div>
  )
}
