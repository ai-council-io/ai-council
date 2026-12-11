import { useCallback, useEffect, useState } from 'react'


// --------------------------------------------------------------------------- #
// useCmdK — workspace command palette keyboard shortcut.                       #
//                                                                             #
// Listens for Cmd+K (macOS) / Ctrl+K (everything else) and toggles an open    #
// state. The caller is responsible for mounting the palette itself; this hook #
// owns only the binding + state. Extracted to `lib/` so unit tests don't      #
// need the palette's own rendering harness.                                    #
// --------------------------------------------------------------------------- #


export interface UseCmdKApi {
  /** `true` when the palette should be mounted + visible. */
  open: boolean
  /** Imperative setter — mirrors Radix's `onOpenChange`. */
  setOpen: (next: boolean) => void
  /** Inverse of `open` — useful for arbitrary trigger buttons. */
  toggle: () => void
}


/**
 * Reads a single key event and decides whether it's the palette shortcut.
 * Exported so downstream code (and unit tests) can reuse the predicate
 * without re-deriving the cross-platform logic.
 */
export function isCmdKEvent(event: KeyboardEvent): boolean {
  if (event.key !== 'k' && event.key !== 'K') return false
  // macOS fires metaKey, Linux/Windows fire ctrlKey. Accepting both
  // keeps users happy on either host — VS Code, Slack, Linear do the
  // same thing.
  return Boolean(event.metaKey) || Boolean(event.ctrlKey)
}


export function useCmdK(): UseCmdKApi {
  const [open, setOpen] = useState(false)

  const toggle = useCallback(() => setOpen((o) => !o), [])

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (!isCmdKEvent(e)) return
      e.preventDefault() // stop the browser's "location bar focus" default
      setOpen((o) => !o)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  return { open, setOpen, toggle }
}
