import type {
  ChatEvent,
  TextDeltaEvent,
  ThinkingDeltaEvent,
  ToolResultEvent,
  ToolStartEvent,
} from '../types/chat-events'


// --------------------------------------------------------------------------- #
// group-chat-events — pure helper that walks an event stream and folds:     #
//   • consecutive `text_delta` events      → single text-group               #
//   • consecutive `thinking_delta` events  → single thinking-group  (T6.3)   #
//   • matching tool_start + tool_result    → single tool-call item   (T6.4)  #
//                                                                             #
// Why text_delta is grouped: claude-code stream-json emits one delta per     #
// content_block_delta — short fragments that can split mid-word. Rendering   #
// each as its own block-level <li> introduces vertical gaps inside a single  #
// logical paragraph (e.g. "claude-haiku-4" / "-5-20251001" on separate      #
// lines).  Joining adjacent deltas restores the prose flow; a non-text     #
// event (tool_start, turn_complete, …) breaks the run, matching the        #
// content-block boundary in the underlying protocol.                        #
//                                                                             #
// Pure + free of React. ChatStream calls this on each render.                #
// --------------------------------------------------------------------------- #


export type RenderItem =
  | { kind: 'text-group'; key: string; events: TextDeltaEvent[] }
  | { kind: 'thinking-group'; key: string; events: ThinkingDeltaEvent[] }
  | {
      kind: 'tool-call'
      key: string
      start: ToolStartEvent
      result?: ToolResultEvent
    }
  | { kind: 'event'; key: string; event: ChatEvent }


export function groupChatEvents(events: readonly ChatEvent[]): RenderItem[] {
  const items: RenderItem[] = []
  let textBuf: TextDeltaEvent[] = []
  let thinkingBuf: ThinkingDeltaEvent[] = []
  // Map from tool-call id → index of its `tool-call` item in `items`.
  // Lets a later `tool_result` find its `tool_start` partner without an
  // O(N) scan when both events are present.
  const pendingToolCallIndex = new Map<string, number>()
  // tool_use_id → index of its `tool-call` item (persistent; unlike
  // pendingToolCallIndex it is NOT cleared when the result folds). The bridge
  // emits (and the DB persists) the SAME tool_start twice — a PARTIAL one with
  // empty input (`input_json: "{}"`) for the stream-json content_block_start,
  // then the COMPLETE one carrying the full input. Without dedupe each pushes
  // another item keyed `tool-call:${id}`, so React sees duplicate keys and
  // mis-reconciles on re-render (tool rows jump to the top of the chat after a
  // task switch). We keep ONE item per tool_use_id and UPDATE its start to the
  // latest event so the complete input — not the empty partial — is rendered.
  const toolItemIndex = new Map<string, number>()

  // Key by the group's POSITION (`items.length` at flush), NOT its delta count.
  // A live group's position is stable as it accumulates deltas (preceding items
  // don't move), so React keeps ONE mounted component instead of remounting on
  // every streamed delta — the old `:${buf.length}` key changed each frame,
  // remounting the group (flicker, lost accordion state) and reshuffling the
  // list under the working indicator. Position also disambiguates multiple text
  // runs in one turn (which share `first.id` = `<prid>:text`).
  function flushText() {
    if (textBuf.length === 0) return
    const first = textBuf[0]!
    items.push({
      kind: 'text-group',
      key: `text-group:${items.length}:${first.id}`,
      events: textBuf,
    })
    textBuf = []
  }

  function flushThinking() {
    if (thinkingBuf.length === 0) return
    const first = thinkingBuf[0]!
    items.push({
      kind: 'thinking-group',
      key: `thinking-group:${items.length}:${first.id}`,
      events: thinkingBuf,
    })
    thinkingBuf = []
  }

  function flushBuffers() {
    flushText()
    flushThinking()
  }

  for (let i = 0; i < events.length; i++) {
    const event = events[i]!

    if (event.type === 'text_delta') {
      flushThinking()
      textBuf.push(event)
      continue
    }

    if (event.type === 'thinking_delta') {
      flushText()
      thinkingBuf.push(event)
      continue
    }

    flushBuffers()

    if (event.type === 'tool_start') {
      const existing = toolItemIndex.get(event.id)
      if (existing !== undefined) {
        // Duplicate tool_start: update the existing item's start to this (later,
        // complete) event so the full input renders, keeping ONE item / unique key.
        const item = items[existing]
        if (item && item.kind === 'tool-call') {
          items[existing] = { ...item, start: event }
        }
        continue
      }
      const idx = items.length
      items.push({
        kind: 'tool-call',
        key: `tool-call:${event.id}`,
        start: event,
      })
      toolItemIndex.set(event.id, idx)
      pendingToolCallIndex.set(event.id, idx)
      continue
    }

    if (event.type === 'tool_result') {
      const idx = pendingToolCallIndex.get(event.id)
      if (idx !== undefined) {
        const item = items[idx]
        if (item && item.kind === 'tool-call') {
          // Fold result into the existing tool-call item — keep the
          // start's stable key so React doesn't unmount/remount the
          // component when result lands.
          items[idx] = { ...item, result: event }
          pendingToolCallIndex.delete(event.id)
          continue
        }
      }
      // Lone tool_result with no preceding start — render as a plain
      // event row. This is defensive; the bridge should never emit a
      // result without a start, but keep the renderer robust.
      items.push({
        kind: 'event',
        key: `tool_result:${event.id}`,
        event,
      })
      continue
    }

    const id = 'id' in event ? event.id : `${event.type}-${i}`
    items.push({ kind: 'event', key: `${event.type}:${id}`, event })
  }

  flushBuffers()

  return items
}
