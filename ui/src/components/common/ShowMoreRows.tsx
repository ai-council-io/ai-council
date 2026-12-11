import { Button } from '@/components/ui/button'
import { ChevronDown, Loader2 } from 'lucide-react'
import { REVEAL_STEP } from '@/lib/use-incremental-reveal'

interface ShowMoreRowsProps {
  shown: number
  total: number
  hidden: number
  onShowMore: () => void
  /** The next rows are on their way from the server (a paged list, ADR-203). */
  loading?: boolean
}

/**
 * Foot of a sliced list — says how much of the set is on screen so a truncated
 * list never reads as a complete one.
 */
export function ShowMoreRows({ shown, total, hidden, onShowMore, loading = false }: Readonly<ShowMoreRowsProps>) {
  if (hidden <= 0) return null
  return (
    <div className="flex flex-col items-center gap-2 pt-2" data-testid="show-more-rows">
      <p className="text-xs text-muted-foreground tabular-nums">
        Showing {shown} of {total}
      </p>
      <Button variant="outline" size="sm" onClick={onShowMore} disabled={loading}>
        {loading ? (
          <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin motion-reduce:animate-none" />
        ) : (
          <ChevronDown className="mr-1.5 h-3.5 w-3.5" />
        )}
        {loading ? 'Loading…' : `Show ${Math.min(hidden, REVEAL_STEP)} more`}
      </Button>
    </div>
  )
}
