import { useState } from 'react'
import { useMediaQuery } from '@/lib/use-media-query'

/** Whether the page is wide enough to stand the facets open, and, when it is not, whether "Filters" opened them. */
export interface Fold {
  /** From `sm`; below it the facets fold behind "Filters". */
  wide: boolean
  open: boolean
  toggle: () => void
}

/** Tailwind's `sm`: from here the facets stand open above the list. */
const WIDE = '(min-width: 640px)'

/** Where `matchMedia` is missing (jsdom) the wide layout is drawn, as on the Knowledge page. */
export function useFold(): Fold {
  const wide = useMediaQuery(WIDE, true)
  const [open, setOpen] = useState(false)
  return { wide, open, toggle: () => setOpen((o) => !o) }
}
