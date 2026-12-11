import { useCallback, useEffect, useState } from 'react'


// --------------------------------------------------------------------------- #
// useCmdP — VS Code-style quick-open shortcut (T5.5, P5, ADR-025).            #
//                                                                             #
// Sibling to useCmdK. Different cognitive model on purpose: Cmd+K is the      #
// full command surface ("anything"), Cmd+P is "jump to an already-open       #
// task". Keeping them on separate shortcuts + separate hooks mirrors the     #
// VS Code convention users already know.                                     #
//                                                                             #
// Note: Cmd+P's browser default is "print". preventDefault is mandatory —    #
// without it the workspace would open the print dialog every time the user    #
// reaches for Cmd+P.                                                          #
// --------------------------------------------------------------------------- #


export interface UseCmdPApi {
  /** `true` when the quick-open panel should be mounted + visible. */
  open: boolean
  /** Imperative setter — mirrors Radix's `onOpenChange`. */
  setOpen: (next: boolean) => void
  /** Inverse of `open` — useful for arbitrary trigger buttons. */
  toggle: () => void
}


export function isCmdPEvent(event: KeyboardEvent): boolean {
  if (event.key !== 'p' && event.key !== 'P') return false
  return Boolean(event.metaKey) || Boolean(event.ctrlKey)
}


export function useCmdP(): UseCmdPApi {
  const [open, setOpen] = useState(false)
  const toggle = useCallback(() => setOpen((o) => !o), [])

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (!isCmdPEvent(e)) return
      // MUST preventDefault — browser default for Cmd+P is print dialog.
      e.preventDefault()
      setOpen((o) => !o)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  return { open, setOpen, toggle }
}
