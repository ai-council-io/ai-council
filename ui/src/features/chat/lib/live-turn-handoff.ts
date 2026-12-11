import { useEffect } from 'react'

/** What decides that this socket's live answer is over. */
export interface LiveTurnState {
  /** This socket streams the conversation on screen. */
  streamingHere: boolean
  /** The socket's `turn_complete` arrived. */
  completedLocally: boolean
  /** The newest persisted turn has no terminal row yet. */
  historyInFlight: boolean
  /** The message the live answer belongs to; null until the bridge has named it. */
  liveTurnPrid: string | null
  /** The turns the transcript has closed. */
  endedTurns: ReadonlySet<string> | undefined
}

/**
 * Is the live answer over? The transcript decides (ADR-043 I3): once its OWN turn has a terminal row,
 * whether or not a frame said so. The socket's `turn_complete` only lets the handoff happen at the first
 * poll that carries the row, so the live bubble never flashes back to a partial one.
 *
 * Without the transcript's word, a missed `turn_complete` and `cancel_ack` left the page on "Working"
 * over a turn the history had closed (knowledge/note/2754175554b04527ab9186d1445dc6ed).
 */
export function liveTurnOver(s: LiveTurnState): boolean {
  if (!s.streamingHere) return false
  if (s.completedLocally && !s.historyInFlight) return true
  return s.liveTurnPrid !== null && (s.endedTurns?.has(s.liveTurnPrid) ?? false)
}

/** Hand the live answer over to the transcript once it is over. */
export function useLiveTurnHandoff(state: LiveTurnState, finalize: () => void): void {
  const over = liveTurnOver(state)
  useEffect(() => {
    if (over) finalize()
  }, [over, finalize])
}
