import { useCallback, useSyncExternalStore } from 'react'


/**
 * Whether a CSS media query matches, kept current as the window crosses it.
 *
 * For a layout that CSS alone cannot switch — one that mounts a different
 * component tree, such as resizable panels on a desktop and one stacked column
 * on a phone. Where a class (`hidden md:block`) can do the job, use the class:
 * it needs no JavaScript and no re-render.
 *
 * Where `matchMedia` does not exist (jsdom, server render) the answer is
 * `fallback`, so a caller should pass the value whose layout is correct on a
 * desktop.
 */
export function useMediaQuery(query: string, fallback = false): boolean {
  const subscribe = useCallback(
    (onChange: () => void) => {
      if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
        return () => {}
      }
      const list = window.matchMedia(query)
      list.addEventListener('change', onChange)
      return () => list.removeEventListener('change', onChange)
    },
    [query],
  )
  const read = () =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia(query).matches
      : fallback
  return useSyncExternalStore(subscribe, read, () => fallback)
}
