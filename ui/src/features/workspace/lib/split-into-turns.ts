import type { RenderItem } from './group-chat-events'

// --------------------------------------------------------------------------- #
// splitIntoTurns — a transcript as a list of TURNS, not a flat event stream.  #
//                                                                             #
// A long task read as one flat stream is unreadable: 684 rows of mostly tool  #
// traffic, with the four sentences a person actually wrote scattered through  #
// it. Reading it the way it happened — ask, work, verdict, ask again — is     #
// what makes a task's history navigable at all.                              #
//                                                                             #
// The boundary is derived, not plumbed. A turn starts at a `user_message` and #
// ends at that turn's `turn_complete` / `error`, which is exactly how a       #
// reader perceives it, and needs no turn id threaded through the render       #
// layer (`ChatStream` receives a flat `ChatEvent[]`; the store's `turnId`     #
// does not survive that boundary).                                            #
// --------------------------------------------------------------------------- #


export interface ChatTurn {
  /** Stable across re-renders: the key of the item that opens the turn. */
  key: string
  /** What the person asked. Empty for a leading run with no user message —
   *  rows that pre-date the first prompt, or a transcript loaded mid-turn. */
  ask: string
  items: RenderItem[]
  /** How the turn ended: `turn_complete`, `error`, or '' while still open. */
  outcome: string
}


function askOf(item: RenderItem): string | null {
  if (item.kind !== 'event' || item.event.type !== 'user_message') return null
  return item.event.content ?? ''
}


function outcomeOf(item: RenderItem): string | null {
  if (item.kind !== 'event') return null
  const type = item.event.type
  return type === 'turn_complete' || type === 'error' ? type : null
}


export function splitIntoTurns(items: readonly RenderItem[]): ChatTurn[] {
  const turns: ChatTurn[] = []
  let current: ChatTurn | null = null

  for (const item of items) {
    const ask = askOf(item)
    if (ask !== null || current === null) {
      current = {
        key: item.key,
        ask: ask ?? '',
        items: [],
        outcome: '',
      }
      turns.push(current)
    }
    current.items.push(item)
    const outcome = outcomeOf(item)
    if (outcome) current.outcome = outcome
  }
  return turns
}

