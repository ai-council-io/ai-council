import { useState } from 'react'

/** How many rows appear at once, and how many each "Show more" adds. */
export const REVEAL_STEP = 100

export interface IncrementalReveal {
  /** How many rows to render right now. */
  limit: number
  /** Rows the current filters match but that are not rendered yet. */
  hidden: number
  showMore: () => void
}

/**
 * Renders a long list in slices instead of all at once.
 *
 * Two lists needed it, for one reason: every row in the DOM at once. Quality's
 * issues (thousands on a large project) froze the page for seconds on each
 * filter click; a review's findings (4 314 on the ten-times load run, ADR-169),
 * each with its Markdown and highlighted code, froze the renderer outright.
 * The reveal resets whenever `resetKey` changes, so narrowing a filter always
 * starts back at the top of the new result set.
 *
 * It does NOT make the data smaller: every row is still fetched and held — only
 * the DOM is sliced. A list too large to fetch needs paging at its source.
 */
export function useIncrementalReveal(total: number, resetKey: string): IncrementalReveal {
  const [reveal, setReveal] = useState({ key: resetKey, limit: REVEAL_STEP })
  // Adjust during render rather than in an effect: a new filter must render its
  // first slice immediately, not one paint later.
  const limit = reveal.key === resetKey ? reveal.limit : REVEAL_STEP

  return {
    limit,
    hidden: Math.max(0, total - limit),
    showMore: () => setReveal({ key: resetKey, limit: limit + REVEAL_STEP }),
  }
}
