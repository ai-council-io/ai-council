import { RefreshCw } from 'lucide-react'

/**
 * Marks a journal row whose run needed a second pass to report a usable summary.
 *
 * ## Why it renders only when true
 *
 * A row without the badge means "no correction was needed"; a row from before the field existed
 * means "not measured". Those are different, and only the second is `null`. Painting a neutral
 * marker on every row would drown the signal, so the badge appears on the exception and the
 * section header carries the count of runs that could not be measured at all — the same shape
 * the answer-quality panel uses for tools whose calls predate its extractor.
 *
 * `attempts` rides in the tooltip rather than the label: it is the PRICE, and a number that
 * reads 2 whether the correction worked or not cannot be the headline.
 */
export function CorrectedBadge({ attempts }: { attempts: number | null }) {
  return (
    <span
      className="inline-flex shrink-0 items-center gap-1 rounded-sm bg-amber-100 px-1 py-0.5 text-[10px] font-medium text-amber-800 dark:bg-amber-950 dark:text-amber-300"
      title={
        `The first answer was unusable; the model was shown its own output and corrected it` +
        (attempts ? ` (${attempts} passes).` : '.')
      }
    >
      <RefreshCw className="h-2.5 w-2.5" />
      corrected
    </span>
  )
}
