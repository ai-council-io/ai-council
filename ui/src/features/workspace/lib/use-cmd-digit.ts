import { useEffect } from 'react'


// --------------------------------------------------------------------------- #
// useCmdDigit — Cmd+1..Cmd+9 tile-position shortcuts (T5.6, P5, ADR-025).    #
//                                                                             #
// Calls the callback with a 1-based digit when the user presses Cmd+1 through #
// Cmd+9 (Ctrl+N on non-macOS). Digits **0** and higher-than-9 are ignored so  #
// Cmd+0 (browser zoom reset) continues to work. Caller decides what the digit #
// means — here we only parse + dispatch.                                      #
// --------------------------------------------------------------------------- #


/**
 * Reads a single key event and returns the 1-based digit if this is a
 * Cmd/Ctrl+Digit press, else `null`. Exported so downstream code + tests
 * can reuse the predicate.
 */
export function parseCmdDigitEvent(event: KeyboardEvent): number | null {
  if (!event.metaKey && !event.ctrlKey) return null
  // `event.key` is '1'..'9' for the Digit keys on every platform; even
  // on keyboards where the digit share a key with a symbol, holding
  // modifier still yields the digit as .key.
  if (event.key.length !== 1) return null
  const code = event.key.charCodeAt(0)
  // ASCII '1' .. '9'
  if (code < 49 || code > 57) return null
  return code - 48
}


/**
 * Binds Cmd+1..Cmd+9 at the window level and calls `onDigit(n)` with
 * n ∈ {1..9}. `preventDefault()` is mandatory — the browser default for
 * Cmd+N is "switch to browser tab N", which would wrench the user out
 * of the whole Council UI without warning.
 *
 * The handler is stable across renders; the caller's `onDigit` is
 * captured via a ref-like closure on each mount so stale callbacks
 * don't fire after unmount.
 */
export function useCmdDigit(onDigit: (digit: number) => void): void {
  useEffect(() => {
    function handler(e: KeyboardEvent) {
      const digit = parseCmdDigitEvent(e)
      if (digit === null) return
      e.preventDefault()
      onDigit(digit)
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [onDigit])
}
