import { Info } from 'lucide-react'
import { cn } from '@/lib/utils'

/**
 * A sentence the reader must not skim past.
 *
 * `caution` is the amber strip the Quality screens use (`CoverageNotice`) for
 * "this reading is not what it appears to be"; `plain` is the neutral one. The
 * caller chooses the tone in the same branch that chose the words, so the two
 * cannot disagree. Borrowed, not invented: the review screens were rejected twice
 * for speaking a vocabulary the rest of the app does not.
 */
export function Notice({
  tone = 'plain',
  children,
}: {
  tone?: 'caution' | 'plain'
  children: React.ReactNode
}) {
  const caution = tone === 'caution'
  return (
    <div
      className={cn(
        'flex max-w-4xl items-start gap-2 rounded-lg border p-3 text-sm',
        caution ? 'border-amber-500/30 bg-amber-500/5' : 'bg-muted/40',
      )}
    >
      <Info
        className={cn(
          'mt-0.5 h-4 w-4 shrink-0',
          caution ? 'text-amber-600 dark:text-amber-400' : 'text-muted-foreground',
        )}
      />
      <div className="min-w-0">{children}</div>
    </div>
  )
}
