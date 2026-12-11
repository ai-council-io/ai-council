import { useEffect, useRef } from 'react'
import { toast } from 'sonner'


// --------------------------------------------------------------------------- #
// useConnectionToast — generic reconnect-toast pattern for any WebSocket       #
// consumer in the UI (T5.8, P5, ADR-025).                                     #
//                                                                             #
// Watches an `isConnected: boolean` prop and emits sonner toasts on          #
// transitions. "Reconnected" strictly means the connection was up, went      #
// down, and came back up — first-ever connect is silent by design so users   #
// don't see a "Reconnected" toast the moment they open a chat tab.           #
//                                                                             #
// The "replayed X events" number comes from the caller. For the current      #
// bridge protocol (pre-T6.7) the number is unknown and the hook omits it     #
// from the toast body. Once the bridge emits resume-from-seq semantics, the  #
// caller will pass the observed replay count and the copy will upgrade.      #
// --------------------------------------------------------------------------- #


export interface UseConnectionToastOptions {
  /** Optional label — shown in the toast body to scope the reconnect
   *  to a specific connection (e.g. "Claude chat", "VM agent"). When
   *  multiple WS surfaces are live simultaneously, the label is how
   *  the user knows which one came back. */
  label?: string
  /** Optional replay count — for T6.7 bridge resume semantics. Set to
   *  `undefined` (default) when the protocol doesn't report it; the
   *  toast body omits the count entirely in that case. */
  replayedEvents?: number
  /** When true, a warning toast fires when the connection drops. Off
   *  by default — most callers already render a visible banner for the
   *  offline state, so a toast would be redundant noise. */
  disconnectWarn?: boolean
}


export function useConnectionToast(
  isConnected: boolean,
  options: UseConnectionToastOptions = {},
): void {
  const { label, replayedEvents, disconnectWarn } = options

  // Track whether the connection has ever been up in this hook's
  // lifetime. Until the first true transition, any false→true is the
  // initial connect and should be silent. After that, false→true is a
  // genuine reconnect.
  const hasEverConnectedRef = useRef(false)
  const prevConnectedRef = useRef(isConnected)

  // Initial mount with isConnected=true means we rendered into an
  // already-connected state (e.g. navigation back to a page with a
  // live hook). Mark as ever-connected so any later drop + recover
  // fires a reconnect toast rather than a silent-first-connect skip.
  useEffect(() => {
    if (isConnected) hasEverConnectedRef.current = true
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    const prev = prevConnectedRef.current
    prevConnectedRef.current = isConnected

    if (prev === isConnected) return // no transition

    if (prev === false && isConnected === true) {
      if (!hasEverConnectedRef.current) {
        // First-ever connect — silent. Mark as connected so the next
        // drop + recover fires the reconnect toast.
        hasEverConnectedRef.current = true
        return
      }
      // Genuine reconnect.
      const scope = label ? `${label} reconnected` : 'Reconnected'
      const body =
        typeof replayedEvents === 'number' && replayedEvents >= 0
          ? `Replayed ${replayedEvents} ${replayedEvents === 1 ? 'event' : 'events'}`
          : undefined
      toast.success(scope, body ? { description: body } : undefined)
      return
    }

    if (prev === true && isConnected === false) {
      if (!disconnectWarn) return
      const scope = label ? `${label} disconnected` : 'Disconnected'
      toast.warning(scope, {
        description: 'Trying to reconnect…',
      })
    }
  }, [isConnected, label, replayedEvents, disconnectWarn])
}
